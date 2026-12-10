@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"
title Sonos Stream - Setup

set "SONOS_STREAM_PYTHON="
set "SONOS_STREAM_FOLDER=%CD%"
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

echo Installing Python packages...
"%SONOS_STREAM_PYTHON%" -m pip install --quiet -r requirements.txt
if errorlevel 1 (
    echo.
    echo Package installation failed. Please check the error above.
    pause
    exit /b 1
)

echo Creating Desktop shortcut...
powershell -NoProfile -Command "$ErrorActionPreference='Stop'; $gui=Join-Path (Split-Path -LiteralPath $env:SONOS_STREAM_PYTHON) 'pythonw.exe'; if (-not (Test-Path -LiteralPath $gui)) { $gui=$env:SONOS_STREAM_PYTHON }; $script=Join-Path $env:SONOS_STREAM_FOLDER 'sonos_stream.pyw'; $w=New-Object -ComObject WScript.Shell; $l=$w.CreateShortcut((Join-Path ([Environment]::GetFolderPath('Desktop')) 'Sonos Stream.lnk')); $l.TargetPath=$gui; $l.Arguments=([string][char]34)+$script+([string][char]34); $l.WorkingDirectory=$env:SONOS_STREAM_FOLDER; $l.IconLocation=$env:SystemRoot+'\System32\SndVol.exe,0'; $l.Save()"
if errorlevel 1 (
    echo Shortcut creation failed. Please check the error above.
    pause
    exit /b 1
)

echo.
echo Done. Launch "Sonos Stream" from your Desktop.
pause
