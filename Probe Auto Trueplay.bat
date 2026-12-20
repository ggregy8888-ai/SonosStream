@echo off
setlocal
cd /d "%~dp0"
set /p "SONOS_PROBE_IP=Speaker IP address: "
if not defined SONOS_PROBE_IP exit /b 1
python -B probe_trueplay.py "%SONOS_PROBE_IP%"
pause
