@echo off
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo Virtual environment ontbreekt. Maak .venv aan en installeer requirements.txt...
    python -m venv .venv
    .venv\Scripts\pip.exe install -r requirements.txt
)
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -m backend.overlay
) else (
    start "" ".venv\Scripts\python.exe" -m backend.overlay
)
exit /b 0
