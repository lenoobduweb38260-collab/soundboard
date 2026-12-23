@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Fabrique dist\WTSoundboard.exe (un seul fichier, sans console), puis le vérifie avec son auto-test.
rem Python 3.12 si possible, comme l'exe publié : avec un Python plus récent, proc-tap n'a pas
rem sa partie native et l'auto-test de l'exe échoue (« manquantes : proctap._native »).
set PY=python
where py >nul 2>nul && set PY=py -3
where py >nul 2>nul && py -3.12 -c "" >nul 2>nul && set PY=py -3.12
if not exist .venv %PY% -m venv .venv
.venv\Scripts\python -c "import sys; sys.exit(sys.version_info[:2] != (3, 12))" || echo Attention : .venv n'est pas en Python 3.12. Installe Python 3.12, efface le dossier .venv, puis relance.
.venv\Scripts\python -m pip install -r requirements.txt pyinstaller || (pause & exit /b 1)
rem nom et version du fichier : Propriétés, onglet Détails. L exe fait ici reste « dev » : pas de mises à jour.
.venv\Scripts\python tools\write_build_info.py --version-seule || (pause & exit /b 1)
rem les memes options que .github/workflows/build.yml (image de demarrage nette, sans outils d essai)
.venv\Scripts\pyinstaller --noconfirm --clean --onefile --windowed --name WTSoundboard --splash assets/splash.png ^
  --icon assets/icon.ico --version-file wt_soundboard/_version_info.txt ^
  --manifest assets/wt_soundboard.manifest ^
  --add-data assets/wt_soundboard_exe.txt:. ^
  --collect-data sv_ttk --collect-submodules pynput --hidden-import scipy.signal ^
  --hidden-import pyaudiowpatch --collect-all proctap --collect-submodules pycaw ^
  --collect-submodules comtypes --hidden-import psutil ^
  --exclude-module setuptools --exclude-module pytest --exclude-module _pytest ^
  --exclude-module pygments --exclude-module pluggy --exclude-module iniconfig ^
  --exclude-module _distutils_hack --exclude-module comtypes.test ^
  run.py || (pause & exit /b 1)
echo.
echo Auto-test de l'exe (rapport dans selftest\selftest.json)...
start /wait "" dist\WTSoundboard.exe --selftest selftest
if errorlevel 1 (echo ECHEC de l'auto-test : regarde selftest\selftest.json & pause & exit /b 1)
echo.
echo OK : dist\WTSoundboard.exe
pause
