@echo off
cd /d "%~dp0"
call settings.bat
python panel_check.py
pause
