@echo off
:: Virtual GST Executive — monthly scheduled run
:: Point Windows Task Scheduler at this file.
:: Suggested schedule: 1st of each month at 09:00 AM.
::
:: Prerequisites: run once to set up —
::   python -m venv .venv
::   .venv\Scripts\pip install -r requirements.txt

cd /d "%~dp0"
call .venv\Scripts\activate.bat

echo [%date% %time%] Starting ingest...
python -m gst_agent.main ingest
if errorlevel 1 goto :error

echo [%date% %time%] Starting process...
python -m gst_agent.main process
if errorlevel 1 goto :error

echo [%date% %time%] Done.
goto :eof

:error
echo [%date% %time%] ERROR — check the output above.
exit /b 1
