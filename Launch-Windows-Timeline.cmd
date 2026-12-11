@echo off
setlocal
cd /d "%~dp0"
set "TIMELINE_OUTPUT=%~dp0windows_timeline\bin\Release\net8.0-windows"
set "TIMELINE_EXE=%TIMELINE_OUTPUT%\WindowsTimeline.exe"
if not exist "%TIMELINE_EXE%" (
    dotnet build "%~dp0windows_timeline\WindowsTimeline.csproj" -c Release --nologo -o "%TIMELINE_OUTPUT%"
    if errorlevel 1 (
        pause
        exit /b 1
    )
)
start "" "%TIMELINE_EXE%" %*
