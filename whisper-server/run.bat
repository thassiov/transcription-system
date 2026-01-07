@echo off
setlocal enabledelayedexpansion
echo Starting Whisper Transcription Server...
echo.

:: Load environment variables from .env if exists
if exist .env (
    for /f "usebackq tokens=1,* delims==" %%a in (".env") do (
        set "line=%%a"
        if not "!line:~0,1!"=="#" if not "%%a"=="" set "%%a=%%b"
    )
)

:: Activate virtual environment
call venv\Scripts\activate.bat

:: Start server
echo Server starting on http://0.0.0.0:9000
echo Press Ctrl+C to stop
echo.
python server.py

pause
