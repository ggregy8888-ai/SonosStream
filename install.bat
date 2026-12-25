@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Sonos Stream Fixed 1.6.2 - Setup

echo Source folder: %~dp0
echo This installer installs Sonos Stream Fixed 1.6.2 separately.
echo.
set "SONOS_STREAM_PYTHON="
set "SONOS_STREAM_PYTHON_CHECK=import sys, operator; print(sys.executable) if operator.ge(sys.version_info, (3, 10)) else sys.exit(1)"
for /f "delims=" %%I in ('py -3 -c "%SONOS_STREAM_PYTHON_CHECK%" 2^>nul') do set "SONOS_STREAM_PYTHON=%%I"
if not defined SONOS_STREAM_PYTHON (
    for /f "delims=" %%I in ('python -c "%SONOS_STREAM_PYTHON_CHECK%" 2^>nul') do set "SONOS_STREAM_PYTHON=%%I"
)

if not defined SONOS_STREAM_PYTHON (
    echo Python 3.10 or later not found. Installing Python 3.12 via winget...
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    if errorlevel 1 (
        echo Python installation failed. Please check the error above.
        pause
        exit /b 1
    )
    echo Python installed. Close this window and run install.bat again.
    pause
    exit /b 0
)

echo Checking Sonos Stream Fixed 1.6.2 for this Windows user...
"%SONOS_STREAM_PYTHON%" "%~dp0setup_windows.py" --interactive %*
set "SETUP_RESULT=%errorlevel%"
if not "%SETUP_RESULT%"=="0" pause
exit /b %SETUP_RESULT%
