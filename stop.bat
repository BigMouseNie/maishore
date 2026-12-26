@echo off
cd /d "%~dp0"
chcp 65001 >nul
powershell.exe -NoProfile -Command "$f='.local\mai\pc\pid';if(Test-Path $f){$n=[int](Get-Content $f);$p=Get-CimInstance Win32_Process -Filter ('ProcessId='+$n);if($p -and $p.CommandLine.Contains('-m maishore') -and (Get-NetTCPConnection -State Listen -LocalAddress 127.0.0.1 -LocalPort 19352 -ErrorAction SilentlyContinue).OwningProcess -eq $n){Stop-Process -Id $n}}"
