@echo off
cd /d "%~dp0"
start "" pythonw.exe "%~dp0claude-pet\main.py" %*
exit /b
