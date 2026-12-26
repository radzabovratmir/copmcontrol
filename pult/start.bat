@echo off
cd /d "%~dp0"
echo [1/3] Proveryayu Python...
set PY=py -3
%PY% --version || set PY=python
%PY% --version || (
  echo Python ne nayden. Vypolni v cmd: py install 3.14
  pause
  exit /b 1
)
if not exist .venv %PY% -m venv .venv
echo [2/3] Stavlyu biblioteki. Pervyy raz eto neskolko minut, ne zakryvay okno...
.venv\Scripts\python -m pip install --disable-pip-version-check -r requirements.txt
if errorlevel 1 (
  echo OSHIBKA ustanovki. Sfotkay eto okno i skin v chat.
  pause
  exit /b 1
)
echo [3/3] Zapuskayu pult...
.venv\Scripts\python server.py
pause
