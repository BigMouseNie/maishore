@echo off
cd /d "%~dp0"
chcp 65001 >nul
if not exist ".local\mai\env\Scripts\python.exe" (
    echo 请先按照 README.md 安装本地环境
    pause
    exit /b 1
)
".local\mai\env\Scripts\python.exe" -B -X utf8 -u -m maishore
if errorlevel 1 pause
