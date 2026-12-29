@echo off
cd /d "%~dp0"
title BliphuB Client Portal

where python >nul 2>nul
if errorlevel 1 (
    echo Python was not found. Install Python 3.11+ from https://www.python.org/downloads/
    echo and tick "Add python.exe to PATH" during setup.
    pause
    exit /b 1
)

if not exist venv (
    echo Creating virtual environment...
    python -m venv venv
)

call venv\Scripts\activate.bat

echo Installing/checking dependencies...
pip install -q -r requirements.txt

if not exist .env (
    copy .env.example .env >nul
)

echo.
echo ============================================================
echo  BliphuB is starting.
echo  Client portal : http://127.0.0.1:5000
echo  Company hub   : http://127.0.0.1:5000/hub   (first run: /setup)
echo  Team console  : http://127.0.0.1:5000/admin
echo  (Ollama must be running in the background: ollama serve)
echo ============================================================
echo.
python app.py

pause
