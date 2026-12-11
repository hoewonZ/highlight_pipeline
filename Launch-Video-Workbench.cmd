@echo off
setlocal
cd /d "%~dp0"
set "GUI_PY=%~dp0runtime\python\pythonw.exe"
if not exist "%GUI_PY%" set "GUI_PY=%LOCALAPPDATA%\Programs\Python\Python311\pythonw.exe"
if not exist "%GUI_PY%" set "GUI_PY=%~dp0.venv-gpu\Scripts\pythonw.exe"
if exist "%GUI_PY%" (
    start "" "%GUI_PY%" -m pipeline.workbench
) else (
    for /f "delims=" %%P in ('where python.exe 2^>nul ^| findstr /i /v /l "WindowsApps"') do (
        start "" "%%P" -m pipeline.workbench
        exit /b
    )
    call "%~dp0Setup-Video-Environment.cmd"
)
