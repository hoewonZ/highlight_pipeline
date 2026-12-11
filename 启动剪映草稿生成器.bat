@echo off
setlocal
cd /d "%~dp0"

if exist ".venv-gpu\Scripts\python.exe" (
    ".venv-gpu\Scripts\python.exe" -m pipeline.jianying_gui
) else (
    python -m pipeline.jianying_gui
)

if errorlevel 1 pause
