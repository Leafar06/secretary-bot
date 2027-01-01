@echo off
cd /d "%~dp0.."
docker compose exec -T secretary python auth.py
if errorlevel 1 (
    echo Start Docker Desktop and run scripts/start.cmd first.
    pause
    exit /b 1
)
echo Enter this code at http://127.0.0.1:8765/
pause
