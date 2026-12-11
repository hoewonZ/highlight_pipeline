@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv-gpu\Scripts\python.exe" (
    python -m venv .venv-gpu
    if errorlevel 1 exit /b 1
)
".venv-gpu\Scripts\python.exe" -m pip install torch==2.8.0 torchvision==0.23.0 torchaudio==2.8.0 --index-url https://download.pytorch.org/whl/cu128
if errorlevel 1 exit /b 1
".venv-gpu\Scripts\python.exe" -m pip install -r requirements-gpu.txt
if errorlevel 1 exit /b 1
".venv-gpu\Scripts\python.exe" -m pipeline.echo_cancel --download
if errorlevel 1 exit /b 1
".venv-gpu\Scripts\python.exe" -m pipeline.check_gpu
exit /b %errorlevel%
