@echo off
echo Starting Backend...
cd /d "%~dp0"
docker compose up -d db redis mqtt backend_api
echo.
echo Backend started:
echo   API:   http://localhost:8000
echo   DB:    localhost:5433
echo   Redis: localhost:6379
echo   MQTT:  localhost:1883
pause
