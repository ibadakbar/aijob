@echo off
cd /d "%~dp0"
.venv\Scripts\python.exe tools\daily_best.py
echo.
echo Saved to data\today_best.md
pause
