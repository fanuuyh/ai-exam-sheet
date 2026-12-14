@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if "%EXAM_SHEET_HOST%"=="" set "EXAM_SHEET_HOST=0.0.0.0"
if "%EXAM_SHEET_PORT%"=="" set "EXAM_SHEET_PORT=18765"
echo Starting AI Exam Sheet on http://127.0.0.1:%EXAM_SHEET_PORT%/ ...
python server.py --host "%EXAM_SHEET_HOST%" --port "%EXAM_SHEET_PORT%"
pause
