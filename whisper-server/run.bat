@echo off
echo Starting Whisper Transcription Server...
echo.

:: Load environment variables from .env if exists
if exist .env (
    for /f "tokens=1,2 delims==" %%a in (.env) do (
        if not "%%a"=="" if not "%%a:~0,1%"=="#" set "%%a=%%b"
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
