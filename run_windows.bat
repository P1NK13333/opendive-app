@echo off
REM Double-click to run OpenDive on Windows (first run installs everything into .venv).
cd /d "%~dp0"
if not exist .venv (
  echo Setting up (one time)...
  py -3.12 -m venv .venv 2>nul || py -3 -m venv .venv || (echo Install Python 3.11+ from python.org & pause & exit /b 1)
  .venv\Scripts\python -m pip install --upgrade pip >nul
  .venv\Scripts\pip install -r requirements.txt || (echo Install failed & pause & exit /b 1)
)
start "" .venv\Scripts\pythonw -m opendive
