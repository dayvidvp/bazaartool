@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Virtual environment ontbreekt. Maak .venv aan en installeer requirements.txt...
    python -m venv .venv
    .venv\Scripts\pip.exe install -r requirements.txt
)
start "" "http://127.0.0.1:8765"
.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8765
