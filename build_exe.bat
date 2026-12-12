@echo off
chcp 65001 >nul
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist .venv %PY% -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pyinstaller || (pause & exit /b 1)
.venv\Scripts\pyinstaller --noconfirm --onefile --windowed --name WTSoundboard run.py || (pause & exit /b 1)
echo.
echo OK : dist\WTSoundboard.exe
pause
