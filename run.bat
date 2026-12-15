@echo off
cd /d "%~dp0"
if not exist venv (
  echo Setting up for the first time, please wait...
  python -m venv venv
)
call venv\Scripts\activate
python -m pip install -q -r requirements.txt
start "" http://localhost:5000
python app.py
pause
