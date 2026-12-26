@echo off
cd /d "%~dp0"
if not exist ".local\mai\env\Scripts\pythonw.exe" (
    echo Please run setup.ps1 first.
    pause
    exit /b 1
)
start "" ".local\mai\env\Scripts\pythonw.exe" -B -X utf8 -m maishore.labeler
