@echo off
cd /d "%~dp0"
call check-preview-context.cmd
if errorlevel 1 exit /b 1
docker compose -p secretary-preview -f compose.yaml -f compose.preview.yaml stop
if errorlevel 1 (
    pause
    exit /b 1
)
