@echo off
setlocal
cd /d "%~dp0"
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\Setup-Video-Environment.ps1" -Mode Test
set "CHECK_EXIT=%errorlevel%"
pause
exit /b %CHECK_EXIT%
