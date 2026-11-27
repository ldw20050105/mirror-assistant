@echo off
cd /d "%~dp0"
powershell -NoProfile -Command "Start-Process -FilePath 'pythonw' -ArgumentList 'mirror_assistant.pyw' -WorkingDirectory '%~dp0' -Verb RunAs"
