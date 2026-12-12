@echo off
chcp 65001 >nul
cd /d "%~dp0"
if exist "env\Scripts\python.exe" (
    "env\Scripts\python.exe" measure_latency.py
    goto result
)
py -3 -V >nul 2>&1
if errorlevel 1 (
    python measure_latency.py
) else (
    py -3 measure_latency.py
)
:result
set "SONOS_MEASURE_RESULT=%errorlevel%"
echo.
pause
exit /b %SONOS_MEASURE_RESULT%
