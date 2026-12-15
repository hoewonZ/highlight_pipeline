@echo off
setlocal
cd /d "%~dp0"
set "OUTPUT=%~dp0windows_timeline\bin\Release\net8.0-windows"
set "WORKBENCH=%OUTPUT%\WindowsTimeline.exe"
if exist "%WORKBENCH%" goto launch

dotnet --list-sdks 2>nul | findstr /r /c:"^[0-9]" >nul
if not errorlevel 1 (
    dotnet build "%~dp0windows_timeline\WindowsTimeline.csproj" -c Release --nologo
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
if not exist "%WORKBENCH%" (
    echo Build with the .NET 8 SDK or restore the complete Release output folder.
    pause
    exit /b 1
)
:launch
start "" "%WORKBENCH%" %*
exit /b %errorlevel%
