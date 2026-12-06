@echo off
cd /d "%~dp0"
pwsh.exe -NoProfile -File "%~dp0Run-Vanilla.ps1"
if errorlevel 1 pause
