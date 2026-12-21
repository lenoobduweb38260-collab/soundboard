@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem Lance l'appli depuis le code source (Python 3.12 conseillé).
rem Python 3.12 si possible (comme l'exe), sinon le plus récent
set PY=python
where py >nul 2>nul && set PY=py -3
where py >nul 2>nul && py -3.12 -c "" >nul 2>nul && set PY=py -3.12
rem « installe.ok » n'est écrit qu'après une installation complète : une installation
rem coupée en route est refaite au lancement suivant
if not exist .venv\installe.ok (
  echo Installation de l'environnement Python...
  if not exist .venv\Scripts\python.exe %PY% -m venv .venv || (echo Python 3.12 est requis : https://www.python.org/downloads/ & pause & exit /b 1)
  .venv\Scripts\python -m pip install --upgrade pip
  .venv\Scripts\python -m pip install -r requirements.txt || (echo L'installation a echoue. Relance lancer.bat. & pause & exit /b 1)
  echo ok> .venv\installe.ok
)
rem Auto-test : lancer.bat --selftest DOSSIER (rapport dans DOSSIER\selftest.json)
if not "%~1"=="--selftest" goto appli
.venv\Scripts\python run.py %*
exit /b %errorlevel%
:appli
start "" .venv\Scripts\pythonw run.py
