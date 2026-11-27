@echo off
chcp 65001 >nul
cd /d "%~dp0"
python "mirror_assistant.pyw"
echo.
echo ---- program exited ----
pause
