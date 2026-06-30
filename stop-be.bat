@echo off
echo Stopping Backend...
cd /d "%~dp0"
docker compose stop db redis mqtt backend_api
echo.
echo Backend stopped.
pause
