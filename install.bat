@echo off
chcp 65001 >nul
cd /d "%~dp0"
title Sonos Stream - Setup

where py >nul 2>&1
if errorlevel 1 (
    echo Python not found. Installing Python 3.12 via winget...
    winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
    echo.
    echo Python installed. Close this window and run install.bat again.
    pause
    exit /b
)

echo Installing Python packages...
py -3 -m pip install --upgrade --quiet pip
py -3 -m pip install --quiet -r requirements.txt
if errorlevel 1 (
    echo.
    echo Package installation failed. Please check the error above.
    pause
    exit /b 1
)

echo Creating Desktop shortcut...
powershell -NoProfile -ExecutionPolicy Bypass -Command "$w=New-Object -ComObject WScript.Shell; $l=$w.CreateShortcut([Environment]::GetFolderPath('Desktop')+'\Sonos Stream.lnk'); $l.TargetPath=(Get-Command pyw.exe).Source; $l.Arguments='\"%~dp0sonos_stream.pyw\"'; $l.WorkingDirectory='%~dp0'; $l.IconLocation=$env:SystemRoot+'\System32\SndVol.exe,0'; $l.Save()"

echo.
echo Done. Launch "Sonos Stream" from your Desktop.
pause
