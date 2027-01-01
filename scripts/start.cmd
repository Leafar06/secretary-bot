@echo off
cd /d "%~dp0.."
if not exist ".env" copy /-y ".env.example" ".env" >nul
if not exist ".env" goto fail
docker compose up -d --build --wait --wait-timeout 90
if errorlevel 1 goto fail
start "" "http://127.0.0.1:8765/"
exit /b 0
:fail
echo Check Docker Desktop and port 8765. See README.md.
pause
exit /b 1
