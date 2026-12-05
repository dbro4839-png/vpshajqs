@echo off
cd /d "%~dp0"
call settings.bat
python bot.py
pause
