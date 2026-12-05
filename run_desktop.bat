@echo off
rem Cortana in her own window (no browser needed).
cd /d "%~dp0"
if not exist .venv (
  py -m venv .venv
)
call .venv\Scripts\activate
python -m pip install --quiet -r requirements.txt
if not exist .env copy .env.example .env
rem pythonw: no console window stays open behind her.
start "" .venv\Scripts\pythonw.exe desktop.py
