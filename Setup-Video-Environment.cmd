@echo off
setlocal
cd /d "%~dp0"
set "SETUP_MODE=%~1"
if not defined SETUP_MODE (
    echo 1. Install Python, dependencies and models
    echo 2. Test setup offline
    choice /c 12 /n /m "Choose 1 or 2: "
    if errorlevel 2 (
        set "SETUP_MODE=Test"
    ) else (
        set "SETUP_MODE=Install"
    )
)
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0Setup-Video-Environment.ps1" -Mode "%SETUP_MODE%"
set "SETUP_EXIT=%ERRORLEVEL%"
pause
exit /b %SETUP_EXIT%
