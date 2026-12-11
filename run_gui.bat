@echo off
rem Highlight Pipeline desktop control panel launcher.
rem GUI needs tkinter (Python 3.11). Pipeline subprocess interpreter is
rem selected inside the app (prefers the project's .venv-gpu environment).
cd /d "%~dp0"
set "GUI_PY=C:\Users\14887\AppData\Local\Programs\Python\Python311\pythonw.exe"
if exist "%GUI_PY%" (
    start "HighlightPipeline" "%GUI_PY%" -m pipeline.gui
) else (
    python -m pipeline.gui
)
