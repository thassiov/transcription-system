@echo off
echo ============================================
echo  Whisper Server - Cleanup
echo ============================================
echo.
echo This will remove:
echo   - venv\ (virtual environment)
echo   - __pycache__\ (Python cache)
echo   - *.pyc files
echo.

set /p confirm="Are you sure? (y/N): "
if /i not "%confirm%"=="y" (
    echo Cancelled.
    exit /b 0
)

echo.
echo Cleaning up...

if exist venv (
    echo Removing venv\...
    rmdir /s /q venv
)

if exist __pycache__ (
    echo Removing __pycache__\...
    rmdir /s /q __pycache__
)

for /r %%f in (*.pyc) do (
    echo Removing %%f
    del /q "%%f"
)

echo.
echo ============================================
echo  Cleanup complete!
echo ============================================
echo.
echo Run install.bat to reinstall.
echo.
pause
