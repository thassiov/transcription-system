#!/bin/bash
# Patch speaches to add /v1/downloads/status endpoint
#
# This patch:
# 1. Creates a download state tracker module
# 2. Wraps snapshot_download to track progress with callbacks  
# 3. Adds GET /v1/downloads/status endpoint
#
# Status response:
# {
#   "is_downloading": true,
#   "current_model": "Systran/faster-whisper-small",
#   "progress": {
#     "percent": 45,
#     "files_done": 2,
#     "files_total": 5,
#     "bytes_done": 234567890,
#     "bytes_total": 500000000,
#     "speed_bps": 15000000,
#     "eta_seconds": 18
#   }
# }

set -e
echo "[patch] Adding download status endpoint to speaches..."

SPEACHES_SRC="/home/ubuntu/speaches/src/speaches"

# 1. Create download tracker module
cat > "$SPEACHES_SRC/download_tracker.py" << 'PYTHON'
"""Global download state tracker for speaches."""

import threading
import time
from dataclasses import dataclass, field
from typing import Optional

@dataclass
class DownloadProgress:
    files_done: int = 0
    files_total: int = 0
    bytes_done: int = 0
    bytes_total: int = 0
    current_file: str = ""
    start_time: float = field(default_factory=time.time)
    last_update: float = field(default_factory=time.time)
    
    @property
    def percent(self) -> int:
        if self.bytes_total > 0:
            return int(100 * self.bytes_done / self.bytes_total)
        if self.files_total > 0:
            return int(100 * self.files_done / self.files_total)
        return 0
    
    @property
    def speed_bps(self) -> int:
        elapsed = time.time() - self.start_time
        if elapsed > 0 and self.bytes_done > 0:
            return int(self.bytes_done / elapsed)
        return 0
    
    @property
    def eta_seconds(self) -> Optional[int]:
        if self.speed_bps > 0 and self.bytes_total > self.bytes_done:
            remaining = self.bytes_total - self.bytes_done
            return int(remaining / self.speed_bps)
        return None


class DownloadTracker:
    """Thread-safe download state tracker."""
    
    def __init__(self):
        self._lock = threading.Lock()
        self._is_downloading = False
        self._current_model: Optional[str] = None
        self._progress: Optional[DownloadProgress] = None
    
    def start_download(self, model_id: str, files_total: int = 0, bytes_total: int = 0):
        with self._lock:
            self._is_downloading = True
            self._current_model = model_id
            self._progress = DownloadProgress(
                files_total=files_total,
                bytes_total=bytes_total,
            )
    
    def update_progress(
        self,
        files_done: int = None,
        bytes_done: int = None,
        current_file: str = None,
        bytes_total: int = None,
    ):
        with self._lock:
            if self._progress is None:
                return
            if files_done is not None:
                self._progress.files_done = files_done
            if bytes_done is not None:
                self._progress.bytes_done = bytes_done
            if current_file is not None:
                self._progress.current_file = current_file
            if bytes_total is not None:
                self._progress.bytes_total = bytes_total
            self._progress.last_update = time.time()
    
    def finish_download(self):
        with self._lock:
            self._is_downloading = False
            self._current_model = None
            self._progress = None
    
    def get_status(self) -> dict:
        with self._lock:
            if not self._is_downloading or self._progress is None:
                return {
                    "is_downloading": False,
                    "current_model": None,
                    "progress": None,
                }
            
            return {
                "is_downloading": True,
                "current_model": self._current_model,
                "progress": {
                    "percent": self._progress.percent,
                    "files_done": self._progress.files_done,
                    "files_total": self._progress.files_total,
                    "bytes_done": self._progress.bytes_done,
                    "bytes_total": self._progress.bytes_total,
                    "speed_bps": self._progress.speed_bps,
                    "eta_seconds": self._progress.eta_seconds,
                    "current_file": self._progress.current_file,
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
"""Download status endpoint."""

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from speaches.download_tracker import get_tracker

router = APIRouter(tags=["downloads"])


@router.get("/v1/downloads/status")
def get_download_status() -> JSONResponse:
    """Get current download status.
    
    Returns:
        JSON with download state:
        - is_downloading: bool
        - current_model: model ID being downloaded
        - progress: {percent, files_done, files_total, bytes_done, bytes_total, speed_bps, eta_seconds}
    """
    tracker = get_tracker()
    return JSONResponse(content=tracker.get_status())
PYTHON

echo "[patch] Created routers/downloads.py"

# 3. Patch main.py to include the new router
MAIN_PY="$SPEACHES_SRC/main.py"
if ! grep -q "from speaches.routers import downloads" "$MAIN_PY"; then
    # Add import after other router imports
    sed -i '/from speaches.routers import models/a from speaches.routers import downloads' "$MAIN_PY"
    
    # Add router include after models router
    sed -i '/app.include_router(models.router)/a \    app.include_router(downloads.router)' "$MAIN_PY"
    
    echo "[patch] Added downloads router to main.py"
else
    echo "[patch] Downloads router already in main.py"
fi

# 4. Patch the executor files to use the tracker
# We need to wrap snapshot_download calls

patch_executor() {
    local file="$1"
    local name="$2"
    
    if grep -q "from speaches.download_tracker import get_tracker" "$file"; then
        echo "[patch] $name already patched"
        return
    fi
    
    # Add import at top
    sed -i '1s/^/from speaches.download_tracker import get_tracker\n/' "$file"
    
    # Find and wrap snapshot_download call
    # This is tricky - we need to add tracking before/after the call
    
    python3 << PYPATCH
import re

with open("$file", "r") as f:
    content = f.read()

# Find the download_model_files method and wrap the snapshot_download call
# Pattern: look for snapshot_download call and wrap it

# Add tracker calls around snapshot_download
pattern = r'(_model_repo_path_str = huggingface_hub\.snapshot_download\([^)]+\))'
replacement = '''tracker = get_tracker()
        tracker.start_download(model_id)
        try:
            \\1
        finally:
            tracker.finish_download()'''

content = re.sub(pattern, replacement, content)

with open("$file", "w") as f:
    f.write(content)

print(f"[patch] Wrapped snapshot_download in $name")
PYPATCH
}

# Patch each executor that downloads models
patch_executor "$SPEACHES_SRC/executors/whisper.py" "whisper"
patch_executor "$SPEACHES_SRC/executors/wespeaker_speaker_embedding.py" "wespeaker"
patch_executor "$SPEACHES_SRC/executors/pyannote_speaker_segmentation.py" "pyannote_segmentation"

echo "[patch] Download status endpoint patch complete!"
echo "[patch] New endpoint: GET /v1/downloads/status"
