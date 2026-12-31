@echo off
if defined DOCKER_HOST goto invalid
docker context inspect --format "{{.Endpoints.docker.Host}}" | "%SystemRoot%\System32\findstr.exe" /B /L /C:"npipe://" /C:"unix://" >nul
if not errorlevel 1 exit /b 0
:invalid
echo Preview requires a local Docker context and no DOCKER_HOST override.
pause
exit /b 1
