"""Пульт: управление компом с телефона через браузер."""
import asyncio
import ctypes
import hmac
import io
import ipaddress
import json
import secrets
import socket
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urlparse

WIN = sys.platform == "win32"
if WIN:  # иначе при масштабе 125–150% мышь мажет мимо
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        ctypes.windll.user32.SetProcessDPIAware()

import mss
from aiohttp import WSMsgType, web
from PIL import Image, ImageDraw
from pynput.keyboard import Controller as Keyboard, Key, KeyCode
from pynput.mouse import Button, Controller as Mouse
try:
    import soundcard as sc  # захват звука компа
except Exception as e:
    sc = None
    print("Звук недоступен:", e)

PORT = 8765
MAX_W, QUALITY, FPS = 1280, 60, 20  # ширина картинки, качество JPEG, кадров в секунду
PIN = sys.argv[1] if len(sys.argv) > 1 else f"{secrets.randbelow(10**6):06d}"
TAILSCALE = ipaddress.ip_network("100.64.0.0/10")
HTML = Path(__file__).with_name("index.html")

mouse, kb = Mouse(), Keyboard()
pool = ThreadPoolExecutor(1)  # mss должен жить в одном потоке
fails = 0

with mss.mss() as s:
    MONITORS = s.monitors  # 0 — все сразу, дальше по одному
ORDER = list(range(1, len(MONITORS))) + ([0] if len(MONITORS) > 2 else [])

if WIN:
    from ctypes import wintypes as W

    class KI(ctypes.Structure):
        _fields_ = [("vk", W.WORD), ("scan", W.WORD), ("flags", W.DWORD),
                    ("time", W.DWORD), ("extra", W.WPARAM)]

    class MI(ctypes.Structure):
        _fields_ = [("dx", W.LONG), ("dy", W.LONG), ("data", W.DWORD),
                    ("flags", W.DWORD), ("time", W.DWORD), ("extra", W.WPARAM)]

    class UNION(ctypes.Union):
        _fields_ = [("ki", KI), ("mi", MI)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", W.DWORD), ("u", UNION)]


def type_text(text):
    if not WIN:
        kb.type(text)
        return
    data = text.encode("utf-16-le", "ignore")
    for i in range(0, len(data), 2):
        code = int.from_bytes(data[i:i + 2], "little")
        for flags in (4, 6):  # юникод: нажал и отпустил, раскладка не важна
            event = INPUT(1, UNION(ki=KI(0, code, flags, 0, 0)))
            ctypes.windll.user32.SendInput(1, ctypes.byref(event), ctypes.sizeof(event))


def letter(c):  # по коду клавиши, чтобы Ctrl+C работал и на русской раскладке
    return KeyCode.from_vk(ord(c.upper())) if WIN else c


CTRL = Key.cmd if sys.platform == "darwin" else Key.ctrl
KEYS = {
    "esc": [Key.esc], "tab": [Key.tab], "enter": [Key.enter], "backspace": [Key.backspace],
    "del": [Key.delete], "up": [Key.up], "down": [Key.down], "left": [Key.left],
    "right": [Key.right], "win": [Key.cmd], "alttab": [Key.alt, Key.tab],
    "altf4": [Key.alt, Key.f4], "copy": [CTRL, letter("c")], "paste": [CTRL, letter("v")],
    "undo": [CTRL, letter("z")], "all": [CTRL, letter("a")], "volup": [Key.media_volume_up],
    "voldown": [Key.media_volume_down], "play": [Key.media_play_pause],
}


def handle(m, held, mon):
    if "x" in m:
        mouse.position = (mon["left"] + int(m["x"] * mon["width"]),
                          mon["top"] + int(m["y"] * mon["height"]))
    t = m["t"]
    if t == "click":
        mouse.click(Button.right if m.get("right") else Button.left)
    elif t == "down":
        mouse.press(Button.left)
        held.add(Button.left)
    elif t == "up":
        mouse.release(Button.left)
        held.discard(Button.left)
    elif t == "scroll":
        mouse.scroll(0, max(-10, min(10, int(m["dy"]))))
    elif t == "text":
        type_text(str(m["s"])[:1000])
    elif t == "key":
        keys = KEYS.get(m["k"], [])
        for k in keys:
            kb.press(k)
        for k in reversed(keys):
            kb.release(k)


def grab(mon, cursor, prev):
    if not hasattr(grab, "sct"):
        grab.sct = mss.mss()
    shot = grab.sct.grab(mon)
    state = (mon["left"], mon["top"], cursor, bytes(shot.raw))
    if state == prev:
        return None, prev  # на экране ничего не поменялось
    img = Image.frombytes("RGB", shot.size, state[-1], "raw", "BGRX")
    if img.width > MAX_W:
        img = img.resize((MAX_W, img.height * MAX_W // img.width), Image.BILINEAR)
    x = (cursor[0] - mon["left"]) * img.width / mon["width"]
    y = (cursor[1] - mon["top"]) * img.height / mon["height"]
    ImageDraw.Draw(img).polygon(
        [(x, y), (x, y + 18), (x + 5, y + 13), (x + 13, y + 13)], fill="white", outline="black")
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=QUALITY)
    return buf.getvalue(), state


async def login(request):
    global fails
    ip = ipaddress.ip_address(request.remote)
    origin = request.headers.get("Origin")
    if not (ip.is_private or ip in TAILSCALE) or (origin and urlparse(origin).netloc != request.host):
        raise web.HTTPForbidden()
    ws = web.WebSocketResponse(heartbeat=20, max_msg_size=16384)
    await ws.prepare(request)
    try:
        pin = str((await ws.receive_json(timeout=30))["pin"])
    except Exception:
        await ws.close()
        return ws, ip, False
    if fails >= 10 or not hmac.compare_digest(pin.encode(), PIN.encode()):
        fails += 1
        await asyncio.sleep(2)
        await ws.send_json({"t": "denied"})
        await ws.close()
        return ws, ip, False
    return ws, ip, True


def record(ws, loop):  # звук компа, работает в отдельном потоке
    try:
        if WIN:
            ctypes.windll.ole32.CoInitializeEx(None, 0)
        loopback = sc.get_microphone(sc.default_speaker().id, include_loopback=True)
        with loopback.recorder(48000, channels=2) as rec:
            while not ws.closed:
                data = rec.record(1920)  # 40 мс
                if data.any() and not ws.closed:  # тишину по сети не гоняем
                    pcm = (data.clip(-1, 1) * 32767).astype("<i2").tobytes()
                    asyncio.run_coroutine_threadsafe(ws.send_bytes(pcm), loop).result(5)
    except Exception as e:
        print("Звук:", e)
        asyncio.run_coroutine_threadsafe(ws.close(), loop)


async def audio_handler(request):
    ws, _, ok = await login(request)
    if ok and sc:
        threading.Thread(target=record, args=(ws, asyncio.get_running_loop()), daemon=True).start()
        async for _msg in ws:  # ждём, пока телефон выключит звук
            pass
    await ws.close()
    return ws


async def ws_handler(request):
    ws, ip, ok = await login(request)
    if not ok:
        return ws

    print(f"[+] Подключился {ip}")
    credits = asyncio.Semaphore(2)  # не слать новые кадры, пока телефон не дорисовал
    held = set()
    sel = {"i": 0}  # какой монитор показываем

    async def stream():
        loop, prev = asyncio.get_running_loop(), None
        while not ws.closed:
            await credits.acquire()
            frame = None
            while not frame:
                started = loop.time()
                try:
                    frame, prev = await loop.run_in_executor(pool, grab, MONITORS[ORDER[sel["i"]]], mouse.position, prev)
                except Exception as e:  # экран заблокирован, окно UAC и т.п.
                    print("Захват экрана:", e)
                    await asyncio.sleep(1)
                await asyncio.sleep(max(0, 1 / FPS - (loop.time() - started)))
            await ws.send_bytes(frame)

    task = asyncio.create_task(stream())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                continue
            try:
                m = json.loads(msg.data)
                if m["t"] == "ack":
                    credits.release()
                elif m["t"] == "monitor":
                    sel["i"] = (sel["i"] + 1) % len(ORDER)
                else:
                    handle(m, held, MONITORS[ORDER[sel["i"]]])
            except Exception as e:
                print("Плохая команда:", e)
    finally:
        task.cancel()
        for button in held:  # не оставить кнопку мыши зажатой
            mouse.release(button)
        print(f"[-] Отключился {ip}")
        await asyncio.gather(task, return_exceptions=True)
    return ws


async def index(_):
    return web.FileResponse(HTML)


async def qr_page(address):
    return web.Response(
        text=f"""<!doctype html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Подключение к пульту</title>
<style>
:root{{color-scheme:dark;font-family:system-ui,sans-serif;background:#0e1420;color:#eaf0fa}}
body{{min-height:100vh;margin:0;display:flex;align-items:center;justify-content:center;text-align:center}}
.card{{background:#171f2e;padding:24px;border-radius:16px}}
img{{display:block;width:min(70vw,320px);height:auto;margin:16px auto;background:white;padding:12px;border-radius:8px}}
code{{font-size:24px;color:#ffb627}}
</style>
</head>
<body>
<main class="card">
  <h1>Наведи телефон на QR-код</h1>
  <img src="/qr.svg" alt="QR-код для подключения">
  <div>или открой: <code>{address}/#{PIN}</code></div>
</main>
</body>
</html>""",
        content_type="text/html",
    )


async def qr_svg(address):
    import qrcode
    from qrcode.image.svg import SvgPathImage

    qr = qrcode.QRCode(border=2)
    qr.add_data(f"{address}/#{PIN}")
    qr.make(fit=True)
    output = io.BytesIO()
    qr.make_image(image_factory=SvgPathImage).save(output)
    return web.Response(body=output.getvalue(), content_type="image/svg+xml")


def my_ip():
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            sock.connect(("10.255.255.255", 1))
            return sock.getsockname()[0]
        except OSError:
            return "127.0.0.1"


if __name__ == "__main__":
    if len(PIN) < 6:
        sys.exit("PIN должен быть минимум 6 символов")
    url = f"http://{my_ip()}:{PORT}"
    print(f"\n  Открой на телефоне: {url}\n  PIN: {PIN}\n  Стоп: Ctrl+C\n")
    try:
        import qrcode
        qr = qrcode.QRCode(border=2)
        qr.add_data(f"{url}/#{PIN}")
        qr.print_ascii(invert=True)
    except Exception:
        pass  # без QR тоже норм, адрес выше
    app = web.Application()
    app.add_routes([
        web.get("/", index),
        web.get("/qr", lambda _request: qr_page(url)),
        web.get("/qr.svg", lambda _request: qr_svg(url)),
        web.get("/ws", ws_handler),
        web.get("/audio", audio_handler),
    ])
    web.run_app(app, host="0.0.0.0", port=PORT, print=None)
