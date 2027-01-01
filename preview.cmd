@echo off
cd /d "%~dp0"
call check-preview-context.cmd
if errorlevel 1 exit /b 1
if not exist ".local\metrics" mkdir ".local\metrics"
if not exist ".local\request.json" type nul > ".local\request.json"
if not exist ".local\host.request" type nul > ".local\host.request"
docker compose -p secretary-preview -f compose.yaml -f compose.preview.yaml up -d --build --wait --wait-timeout 90
if errorlevel 1 (
    echo Check Docker Desktop and port 8765. See README.md.
    pause
    exit /b 1
)
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" -I monitor.py
    start "" ".venv\Scripts\pythonw.exe" -I docker_agent.py
    start "" ".venv\Scripts\pythonw.exe" -I host_agent.py --preview
) else (
    start "" pythonw.exe -I monitor.py
    start "" pythonw.exe -I docker_agent.py
    start "" pythonw.exe -I host_agent.py --preview
)
start "" "http://127.0.0.1:8765/#monitor"
