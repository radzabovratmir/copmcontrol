@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul

echo [1/3] Proveryayu Python...
set "PY=py -3"
%PY% --version >nul 2>&1
if errorlevel 1 set "PY=python"
%PY% --version >nul 2>&1
if errorlevel 1 (
  echo Python ne nayden. Ustanovi Python s python.org i otmet Add python.exe to PATH.
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  %PY% -m venv .venv
  if errorlevel 1 (
    echo Ne udalos sozdat virtualnoe okruzhenie.
    pause
    exit /b 1
  )
)

echo [2/3] Stavlyu biblioteki. Pervyy raz eto neskolko minut, ne zakryvay okno...
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo OSHIBKA ustanovki. Sfotkay eto okno i skin v chat.
  pause
  exit /b 1
)

echo [3/3] Zapuskayu pult...
".venv\Scripts\python.exe" server.py
if errorlevel 1 pause
