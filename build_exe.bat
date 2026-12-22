@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Fabrique dist\WTSoundboard.exe (un seul fichier, sans console), puis le vérifie avec son auto-test.
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
if not exist .venv %PY% -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt pyinstaller || (pause & exit /b 1)
rem nom et version du fichier : Propriétés, onglet Détails. L exe fait ici reste « dev » : pas de mises à jour.
.venv\Scripts\python tools\write_build_info.py --version-seule || (pause & exit /b 1)
.venv\Scripts\pyinstaller --noconfirm --clean --onefile --windowed --name WTSoundboard --splash assets/splash.png ^
  --icon assets/icon.ico --version-file wt_soundboard/_version_info.txt ^
  --collect-data sv_ttk --collect-submodules pynput --hidden-import scipy.signal ^
  --hidden-import pyaudiowpatch --collect-all proctap --collect-submodules pycaw ^
  --collect-submodules comtypes --hidden-import psutil ^
  run.py || (pause & exit /b 1)
echo.
echo Auto-test de l'exe (rapport dans selftest\selftest.json)...
start /wait "" dist\WTSoundboard.exe --selftest selftest
if errorlevel 1 (echo ECHEC de l'auto-test : regarde selftest\selftest.json & pause & exit /b 1)
echo.
echo OK : dist\WTSoundboard.exe
pause
