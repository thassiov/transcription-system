#!/bin/bash
# Patch speaches to add /v1/downloads/status endpoint
#
# This patch:
# 1. Creates a download state tracker module (tracks big file downloads only)
# 2. Patches xet_get in file_download.py to report progress
# 3. Adds GET /v1/downloads/status endpoint
#
# Status response:
# {
#   "is_downloading": true,
#   "models_done": 1,
#   "models_total": 3,
#   "current": {
#     "model": "Systran/faster-whisper-small",
#     "file": "model.bin",
#     "bytes_done": 234567890,
#     "bytes_total": 483546902,
#     "speed_bps": 15000000,
#     "eta_seconds": 18
#   }
# }

set -e
echo "[patch] Adding download status endpoint to speaches..."

SPEACHES_SRC="/home/ubuntu/speaches/src/speaches"

# 1. Create download tracker module - simplified for big files only
cat > "$SPEACHES_SRC/download_tracker.py" << 'PYTHON'
"""Download state tracker for speaches.

Tracks only the big file downloads (model.bin, model.onnx) via xet_get.
Small metadata files are ignored since they download instantly.
"""

import threading
import time
from typing import Optional


class DownloadTracker:
    """Thread-safe download state tracker."""
    
    def __init__(self):
        self._lock = threading.Lock()
        self._is_downloading = False
        self._models_done = 0
        self._models_total = 0
        # Current download state
        self._current_model: Optional[str] = None
        self._current_file: Optional[str] = None
        self._bytes_done: int = 0
        self._bytes_total: int = 0
        self._file_start_time: float = 0
    
    def set_models_total(self, total: int):
        """Set total number of models to download."""
        with self._lock:
            self._models_total = total
    
    def start_model(self, model_id: str):
        """Called when a model download starts."""
        with self._lock:
            self._is_downloading = True
            self._current_model = model_id
            # Reset file state
            self._current_file = None
            self._bytes_done = 0
            self._bytes_total = 0
            self._file_start_time = 0
    
    def file_started(self, filename: str, total_bytes: int):
        """Called when the big file (model.bin/onnx) starts downloading."""
        with self._lock:
            self._current_file = filename
            self._bytes_done = 0
            self._bytes_total = total_bytes
            self._file_start_time = time.time()
    
    def bytes_downloaded(self, n: int):
        """Called for each chunk downloaded."""
        with self._lock:
            self._bytes_done += n
    
    def finish_model(self):
        """Called when a model download completes."""
        with self._lock:
            self._models_done += 1
            self._current_model = None
            self._current_file = None
            self._bytes_done = 0
            self._bytes_total = 0
            self._file_start_time = 0
            # Check if all done
            if self._models_done >= self._models_total:
                self._is_downloading = False
    
    def _calc_speed_bps(self) -> Optional[int]:
        """Calculate download speed in bytes/sec."""
        if self._file_start_time <= 0 or self._bytes_done <= 0:
            return None
        elapsed = time.time() - self._file_start_time
        if elapsed <= 0:
            return None
        return int(self._bytes_done / elapsed)
    
    def _calc_eta_seconds(self, speed_bps: Optional[int]) -> Optional[int]:
        """Calculate ETA in seconds."""
        if speed_bps is None or speed_bps <= 0:
            return None
        remaining = self._bytes_total - self._bytes_done
        if remaining <= 0:
            return 0
        return int(remaining / speed_bps)
    
    def get_status(self) -> dict:
        with self._lock:
            if not self._is_downloading:
                return {
                    "is_downloading": False,
                    "models_done": self._models_done,
                    "models_total": self._models_total,
                    "current": None,
                }
            
            speed = self._calc_speed_bps()
            eta = self._calc_eta_seconds(speed)
            
            return {
                "is_downloading": True,
                "models_done": self._models_done,
                "models_total": self._models_total,
                "current": {
                    "model": self._current_model,
                    "file": self._current_file,
                    "bytes_done": self._bytes_done,
                    "bytes_total": self._bytes_total,
                    "speed_bps": speed,
                    "eta_seconds": eta,
                },
            }


# Global singleton
_tracker = DownloadTracker()

def get_tracker() -> DownloadTracker:
    return _tracker
PYTHON

echo "[patch] Created download_tracker.py"

# 2. Create the download status router
cat > "$SPEACHES_SRC/routers/downloads.py" << 'PYTHON'
"""Download status endpoints."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from speaches.download_tracker import get_tracker

router = APIRouter(tags=["downloads"])


class InitDownloadsRequest(BaseModel):
    models_total: int


@router.post("/v1/downloads/init")
def init_downloads(request: InitDownloadsRequest) -> JSONResponse:
    """Initialize download tracking with total model count.
    
    Call this before starting model downloads to set the total count.
    """
    tracker = get_tracker()
    tracker.set_models_total(request.models_total)
    return JSONResponse(content={"status": "ok", "models_total": request.models_total})


@router.get("/v1/downloads/status")
def get_download_status() -> JSONResponse:
    """Get current model download status.
    
    Returns:
        JSON with download state:
        - is_downloading: bool - whether any download is in progress
        - models_done: int - number of models completed
        - models_total: int - total models to download
        - current: object or null - current download info
            - model: model ID being downloaded
            - file: filename (model.bin, model.onnx)
            - bytes_done: bytes downloaded so far
            - bytes_total: total file size in bytes
            - speed_bps: download speed in bytes/sec (or null)
            - eta_seconds: estimated time remaining (or null)
    """
    tracker = get_tracker()
    return JSONResponse(content=tracker.get_status())
PYTHON

echo "[patch] Created routers/downloads.py"

# 3. Patch main.py to include the new router
MAIN_PY="$SPEACHES_SRC/main.py"
if ! grep -q "downloads" "$MAIN_PY"; then
    # Use Python for reliable patching
    python3 - "$MAIN_PY" << 'PYPATCH'
import sys

main_py = sys.argv[1]

with open(main_py, "r") as f:
    content = f.read()

# Add import after the models import block
import_line = "from speaches.routers.downloads import router as downloads_router"
# Find the models import and add after it
if "from speaches.routers.models import" in content:
    content = content.replace(
        "from speaches.routers.models import (\n    router as models_router,\n)",
        "from speaches.routers.models import (\n    router as models_router,\n)\n" + import_line
    )
else:
    # Fallback: add after all imports
    lines = content.split("\n")
    for i, line in enumerate(lines):
        if line.startswith("from speaches.routers.") and i + 1 < len(lines) and not lines[i+1].startswith("from speaches"):
            lines.insert(i + 1, import_line)
            break
    content = "\n".join(lines)

# Add router include after models_router include
if "app.include_router(models_router" in content:
    content = content.replace(
        "app.include_router(models_router, dependencies=http_dependencies)",
        "app.include_router(models_router, dependencies=http_dependencies)\n    app.include_router(downloads_router)"
    )

with open(main_py, "w") as f:
    f.write(content)

print("[patch] Added downloads router to main.py")
PYPATCH
else
    echo "[patch] Downloads router already in main.py"
fi

# 4. Patch model_registry.py to wrap download_model_files_if_not_exist with start_model/finish_model
# This ensures tracking works for both fresh downloads AND cached models
echo "[patch] Patching model_registry.py..."
MODEL_REGISTRY="$SPEACHES_SRC/model_registry.py"
if ! grep -q "download_tracker" "$MODEL_REGISTRY"; then
    python3 - "$MODEL_REGISTRY" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Add import at the top
content = "from speaches.download_tracker import get_tracker\n" + content

# Replace the download_model_files_if_not_exist method to add tracking
old_method = '''    def download_model_files_if_not_exist(self, model_id: str) -> bool:
        try:
            self.get_model_files(model_id)
        except Exception:  # noqa: BLE001
            self.download_model_files(model_id)
            return True
        return False'''

new_method = '''    def download_model_files_if_not_exist(self, model_id: str) -> bool:
        tracker = get_tracker()
        tracker.start_model(model_id)
        try:
            self.get_model_files(model_id)
            # Model already cached
            return False
        except Exception:  # noqa: BLE001
            self.download_model_files(model_id)
            return True
        finally:
            tracker.finish_model()'''

content = content.replace(old_method, new_method)

with open(file_path, "w") as f:
    f.write(content)

print("[patch] model_registry.py patched")
PYPATCH
else
    echo "[patch] model_registry.py already patched"
fi

# 5. Patch HuggingFace file_download.py to track xet_get downloads (big files only)
# We skip http_get since those are small metadata files that download instantly
echo "[patch] Patching file_download.py for xet_get progress..."
HF_DOWNLOAD="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/huggingface_hub/file_download.py"

python3 - "$HF_DOWNLOAD" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Add import for our tracker at the top (after other imports)
if "from speaches.download_tracker import" not in content:
    content = content.replace(
        "from .utils.tqdm import _get_progress_bar_context",
        '''from .utils.tqdm import _get_progress_bar_context
try:
    from speaches.download_tracker import get_tracker as _get_download_tracker
    _HAS_DOWNLOAD_TRACKER = True
except ImportError:
    _HAS_DOWNLOAD_TRACKER = False'''
    )

# Patch xet_get function for large file downloads (model.bin, model.onnx)
# This is where the actual big files are downloaded via HuggingFace's XET storage
if "xet_get" in content and "# Track xet download progress" not in content:
    content = content.replace(
        '''    progress_cm = _get_progress_bar_context(
        desc=displayed_filename,
        log_level=logger.getEffectiveLevel(),
        total=expected_size,
        initial=0,
        name="huggingface_hub.xet_get",
        _tqdm_bar=_tqdm_bar,
    )

    with progress_cm as progress:

        def progress_updater(progress_bytes: float):
            progress.update(progress_bytes)''',
        '''    progress_cm = _get_progress_bar_context(
        desc=displayed_filename,
        log_level=logger.getEffectiveLevel(),
        total=expected_size,
        initial=0,
        name="huggingface_hub.xet_get",
        _tqdm_bar=_tqdm_bar,
    )

    # Track xet download progress
    if _HAS_DOWNLOAD_TRACKER:
        _tracker = _get_download_tracker()
        _tracker.file_started(displayed_filename or "", expected_size or 0)

    with progress_cm as progress:

        def progress_updater(progress_bytes: float):
            if _HAS_DOWNLOAD_TRACKER:
                _tracker.bytes_downloaded(int(progress_bytes))
            progress.update(progress_bytes)'''
    )

with open(file_path, "w") as f:
    f.write(content)

print("[patch] file_download.py patched for xet_get progress")
PYPATCH

echo "[patch] Download status endpoint patch complete!"
echo "[patch] New endpoint: GET /v1/downloads/status"
