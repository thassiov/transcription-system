@echo off
echo ============================================
echo  Install Whisper Server as Windows Service
echo  (Runs automatically at startup)
echo ============================================
echo.

:: Check admin
net session >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Please run as Administrator!
    echo Right-click and select "Run as administrator"
    pause
    exit /b 1
)

:: Get current directory
set "SCRIPT_DIR=%~dp0"
set "PYTHON_PATH=%SCRIPT_DIR%venv\Scripts\python.exe"
set "SERVER_PATH=%SCRIPT_DIR%server.py"

:: Check if venv exists
if not exist "%PYTHON_PATH%" (
    echo [ERROR] Virtual environment not found!
    echo Run install.bat first
    pause
    exit /b 1
)

echo.
echo Using NSSM to install Windows service...
echo.

:: Download NSSM if not present
if not exist nssm.exe (
    echo Downloading NSSM...
    powershell -Command "Invoke-WebRequest -Uri 'https://nssm.cc/release/nssm-2.24.zip' -OutFile 'nssm.zip'"
    powershell -Command "Expand-Archive -Path 'nssm.zip' -DestinationPath '.'"
    copy nssm-2.24\win64\nssm.exe nssm.exe
    rmdir /s /q nssm-2.24
    del nssm.zip
)

:: Remove existing service if present
nssm stop WhisperServer >nul 2>&1
nssm remove WhisperServer confirm >nul 2>&1

:: Install service
echo Installing service...
nssm install WhisperServer "%PYTHON_PATH%" "%SERVER_PATH%"
nssm set WhisperServer AppDirectory "%SCRIPT_DIR%"
nssm set WhisperServer DisplayName "Whisper Transcription Server"
nssm set WhisperServer Description "GPU-accelerated audio/video transcription API"
nssm set WhisperServer Start SERVICE_AUTO_START
nssm set WhisperServer AppStdout "%SCRIPT_DIR%logs\service.log"
nssm set WhisperServer AppStderr "%SCRIPT_DIR%logs\error.log"

:: Create logs directory
if not exist logs mkdir logs

:: Start service
echo Starting service...
nssm start WhisperServer

echo.
echo ============================================
echo  Service Installed!
echo ============================================
echo.
echo Service name: WhisperServer
echo Status: Running
echo Startup: Automatic
echo.
echo Logs: %SCRIPT_DIR%logs\
echo.
echo Management commands:
echo   nssm status WhisperServer
echo   nssm stop WhisperServer
echo   nssm start WhisperServer
echo   nssm remove WhisperServer confirm
echo.

pause
