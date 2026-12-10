@echo off
cd /d "%~dp0"
echo Starting Parent Name Extractor on http://0.0.0.0:5000 ...
echo Local URL: http://127.0.0.1:5000
echo Press Ctrl+C to stop.
python app.py
pause

