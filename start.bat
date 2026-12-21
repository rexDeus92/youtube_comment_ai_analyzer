@echo off
cd /d "%~dp0"
start "" cmd /c ".venv\Scripts\activate && uvicorn app.main:app --port 8050"
timeout /t 2 /nobreak >nul
start "" chrome --app=http://127.0.0.1:8050