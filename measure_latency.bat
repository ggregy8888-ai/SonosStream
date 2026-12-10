@echo off
chcp 65001 >nul
cd /d "%~dp0"
py -3 -V >nul 2>&1
if errorlevel 1 (
    python measure_latency.py
) else (
    py -3 measure_latency.py
)
set "SONOS_MEASURE_RESULT=%errorlevel%"
echo.
pause
exit /b %SONOS_MEASURE_RESULT%
