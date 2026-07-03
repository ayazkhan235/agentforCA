@echo off
:: Virtual GST Executive — monthly scheduled run
:: Point Windows Task Scheduler at this file.
:: Suggested schedule: 5th of each month at 09:00 AM.
::   (GSTR-1 filing deadline is the 11th; running on the 5th leaves the CA
::    several days to review and file in TaxPower.)
::
:: Prerequisites: run once to set up —
::   python -m venv .venv
::   .venv\Scripts\pip install -r requirements.txt
::
:: All output is appended to logs\run.log so scheduled runs leave a trail.

cd /d "%~dp0"
if not exist logs mkdir logs
call .venv\Scripts\activate.bat

echo [%date% %time%] Starting ingest... >> logs\run.log 2>&1
python -m gst_agent.main ingest >> logs\run.log 2>&1
if errorlevel 1 goto :error

echo [%date% %time%] Starting process... >> logs\run.log 2>&1
python -m gst_agent.main process >> logs\run.log 2>&1
if errorlevel 1 goto :error

echo [%date% %time%] Done. >> logs\run.log 2>&1
goto :eof

:error
echo [%date% %time%] ERROR - check logs\run.log >> logs\run.log 2>&1
exit /b 1
