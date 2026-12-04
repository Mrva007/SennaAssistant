@echo off
title SennaAssistant Core Server
cd /d "%~dp0"

echo [1/2] Otvaram SennaAssistant GUI u browseru...
start "" http://localhost:8000

echo [2/2] Pokrecem Core server...
".venv\Scripts\python.exe" -m uvicorn core.main:app --host 0.0.0.0 --port 8000 --reload

pause