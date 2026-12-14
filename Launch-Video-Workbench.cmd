@echo off
setlocal
cd /d "%~dp0"
echo 1. Windows WPF
echo 2. Python GUI
echo 3. Set up or check runtime
choice /c 123 /n /m "Select [1/2/3]: "
if errorlevel 255 exit /b 1
if errorlevel 3 goto setup
if errorlevel 2 goto python
if not errorlevel 1 exit /b 0

set "OUTPUT=%~dp0windows_timeline\bin\WpfDesktop"
set "WORKBENCH=%OUTPUT%\WindowsTimeline.exe"
dotnet --list-sdks 2>nul | findstr /r /c:"^[0-9]" >nul
if not errorlevel 1 (
    dotnet build "%~dp0windows_timeline\WindowsTimeline.csproj" -c Release --nologo -o "%OUTPUT%"
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
if not exist "%WORKBENCH%" (
    echo Build with the .NET 8 SDK or copy the complete WpfDesktop folder.
    pause
    exit /b 1
)
start "" "%WORKBENCH%" --home 1 %*
exit /b %errorlevel%

:python
set "GUI_PY=%~dp0runtime\python\pythonw.exe"
if not exist "%GUI_PY%" set "GUI_PY=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not exist "%GUI_PY%" set "GUI_PY=%~dp0.venv-gpu\Scripts\pythonw.exe"
if exist "%GUI_PY%" (
    start "HighlightPipeline" "%GUI_PY%" -m pipeline.gui
    exit /b
)
python -m pipeline.gui
set "PYTHON_EXIT=%errorlevel%"
if not "%PYTHON_EXIT%"=="0" pause
exit /b %PYTHON_EXIT%

:setup
echo 1. Install runtime
echo 2. Check setup offline
choice /c 12 /n /m "Select [1/2]: "
if errorlevel 255 exit /b 1
if not errorlevel 1 exit /b 0
if errorlevel 2 (
    set "SETUP_MODE=Test"
) else (
    set "SETUP_MODE=Install"
)
powershell.exe -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\Setup-Video-Environment.ps1" -Mode "%SETUP_MODE%"
set "SETUP_EXIT=%errorlevel%"
pause
exit /b %SETUP_EXIT%
