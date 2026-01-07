@echo off
echo ============================================
echo  Whisper Transcription Server - Installer
echo  For Windows with NVIDIA GPU (GTX 1650)
echo ============================================
echo.

:: Check Python
python --version >nul 2>&1
if errorlevel 1 (
    echo [ERROR] Python not found! 
    echo Please install Python 3.11 from https://python.org
    echo Make sure to check "Add Python to PATH" during installation
    pause
    exit /b 1
)

echo [OK] Python found
python --version

:: Check NVIDIA GPU
nvidia-smi >nul 2>&1
if errorlevel 1 (
    echo [WARNING] nvidia-smi not found - GPU might not work
    echo Make sure NVIDIA drivers are installed
) else (
    echo [OK] NVIDIA GPU detected
    nvidia-smi --query-gpu=name,memory.total --format=csv,noheader
)

echo.
echo ============================================
echo  Step 1: Creating virtual environment
echo ============================================
python -m venv venv
if errorlevel 1 (
    echo [ERROR] Failed to create virtual environment
    pause
    exit /b 1
)

:: Activate venv
call venv\Scripts\activate.bat

echo.
echo ============================================
echo  Step 2: Installing PyTorch with CUDA
echo ============================================
echo This may take a few minutes...
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu118
if errorlevel 1 (
    echo [ERROR] Failed to install PyTorch
    pause
    exit /b 1
)

echo.
echo ============================================
echo  Step 3: Installing WhisperX
echo ============================================
pip install whisperx
if errorlevel 1 (
    echo [ERROR] Failed to install WhisperX
    pause
    exit /b 1
)

echo.
echo ============================================
echo  Step 4: Installing other dependencies
echo ============================================
pip install flask flask-cors python-dotenv ffmpeg-python
if errorlevel 1 (
    echo [ERROR] Failed to install dependencies
    pause
    exit /b 1
)

echo.
echo ============================================
echo  Step 5: Checking FFmpeg
echo ============================================
ffmpeg -version >nul 2>&1
if errorlevel 1 (
    echo [WARNING] FFmpeg not found in PATH
    echo.
    echo Please install FFmpeg:
    echo   1. Download from https://ffmpeg.org/download.html
    echo   2. Or use: winget install ffmpeg
    echo   3. Add to PATH and restart terminal
    echo.
) else (
    echo [OK] FFmpeg found
)

echo.
echo ============================================
echo  Step 6: Setup HuggingFace token (optional)
echo ============================================
echo.
echo For speaker diarization, you need a HuggingFace token:
echo   1. Create account at https://huggingface.co
echo   2. Get token at https://huggingface.co/settings/tokens
echo   3. Accept terms at https://huggingface.co/pyannote/speaker-diarization-3.1
echo   4. Create a .env file with: HF_TOKEN=your_token_here
echo.

:: Create .env template
if not exist .env (
    echo # HuggingFace token for speaker diarization > .env
    echo # Get your token at: https://huggingface.co/settings/tokens >> .env
    echo # HF_TOKEN=hf_xxxxxxxxxxxxxxxxxxxx >> .env
    echo [OK] Created .env template
)

echo.
echo ============================================
echo  Installation Complete!
echo ============================================
echo.
echo To start the server:
echo   1. Run: run.bat
echo   2. Or manually: venv\Scripts\activate ^& python server.py
echo.
echo Server will be available at: http://localhost:9000
echo.
echo Test with:
echo   curl http://localhost:9000/health
echo.
echo If you need to reinstall:
echo   1. Run: clean.bat (removes venv)
echo   2. Run: install.bat again
echo.

pause
