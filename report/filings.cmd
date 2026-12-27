@echo off
rem run by Task Scheduler "net-finder-filings" (see report/filings.py)
chcp 65001 >nul
set PYTHONIOENCODING=utf-8
set PYTHONUNBUFFERED=1
cd /d "%~dp0.."
"C:\Users\siroc\AppData\Local\Programs\Python\Python312\python.exe" report\filings.py %* >> data\logs\filings_console.log 2>&1
