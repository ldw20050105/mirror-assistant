@echo off
setlocal
cd /d "%~dp0"
where pythonw >nul 2>nul
if %errorlevel%==0 (
    start "" pythonw "mirror_assistant.pyw"
    exit /b 0
)
where pyw >nul 2>nul
if %errorlevel%==0 (
    start "" pyw "mirror_assistant.pyw"
    exit /b 0
)
echo Python was not found. Please install Python 3.10 or newer.
pause
