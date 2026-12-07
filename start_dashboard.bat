@echo off
REM Double-click to open the Job Agent dashboard
cd /d "%~dp0"
if exist .venv\Scripts\activate call .venv\Scripts\activate
python ui.py
pause
