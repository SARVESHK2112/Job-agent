@echo off
REM Daily run for Windows Task Scheduler. Edit the folder path below.
cd /d "C:\Users\YOU\job-agent"
call .venv\Scripts\activate
python main.py run >> data\run.log 2>&1
