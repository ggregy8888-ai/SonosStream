@echo off
setlocal
cd /d "%~dp0"
title Sonos Stream Fixed 1.6.0
echo Launching Sonos Stream Fixed 1.6.0 from %~dp0
python -B -c "import sys,tkinter,numpy,scipy,soundcard,soundfile,soco,lameenc;sys.exit(sys.version_info < (3,10))" >nul 2>&1
if not errorlevel 1 (
    python -B sonos_stream.pyw
    goto result
)
py -3 -B -c "import sys,tkinter,numpy,scipy,soundcard,soundfile,soco,lameenc;sys.exit(sys.version_info < (3,10))" >nul 2>&1
if errorlevel 1 (
    echo Python 3.10+ with the audio packages is required.
    echo See README.txt or run install.bat for a separate installation.
    pause
    exit /b 1
)
py -3 -B sonos_stream.pyw
:result
if errorlevel 1 (
    echo Launch failed. Check the log in %APPDATA%\SonosStreamFixed160.
    pause
    exit /b 1
)
