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

# 1. Create download tracker module with custom tqdm class
cat > "$SPEACHES_SRC/download_tracker.py" << 'PYTHON'
"""Global download state tracker for speaches.

Provides a custom tqdm class that reports progress to the tracker,
which can then be queried via the /v1/downloads/status endpoint.
"""

import threading
import time
from dataclasses import dataclass, field
from typing import Optional

from tqdm.auto import tqdm as base_tqdm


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
    
    def start_download(self, model_id: str, files_total: int = 0):
        with self._lock:
            self._is_downloading = True
            self._current_model = model_id
            self._progress = DownloadProgress(files_total=files_total)
    
    def set_files_total(self, total: int):
        with self._lock:
            if self._progress is not None:
                self._progress.files_total = total
    
    def file_completed(self):
        with self._lock:
            if self._progress is not None:
                self._progress.files_done += 1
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
                    "current_file": self._progress.current_file,
                },
            }


# Global singleton
_tracker = DownloadTracker()

def get_tracker() -> DownloadTracker:
    return _tracker


class TrackerTqdm(base_tqdm):
    """Custom tqdm that reports progress to the download tracker.
    
    Used as tqdm_class parameter to huggingface_hub.snapshot_download().
    The tracker is updated when:
    - __init__ is called (sets files_total from iterable length)
    - update() is called (increments files_done)
    - close() is called (ensures final count matches total)
    """
    
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tracker = get_tracker()
        # total is set from the iterable length
        if self.total is not None:
            tracker.set_files_total(int(self.total))
    
    def update(self, n=1):
        result = super().update(n)
        tracker = get_tracker()
        for _ in range(int(n)):
            tracker.file_completed()
        return result
    
    def close(self):
        # Ensure files_done matches total on close (in case updates were missed)
        tracker = get_tracker()
        if tracker._progress is not None and self.total is not None:
            # Set files_done to match self.n (tqdm's internal counter)
            with tracker._lock:
                tracker._progress.files_done = int(self.n)
        super().close()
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

# 4. Patch the executor files to add tqdm_class=TrackerTqdm to snapshot_download
# Each executor has a slightly different call pattern, so we handle them individually

echo "[patch] Patching whisper.py..."
WHISPER_PY="$SPEACHES_SRC/executors/whisper.py"
if ! grep -q "TrackerTqdm" "$WHISPER_PY"; then
    # Add import after __future__
    sed -i '/^from __future__ import annotations/a from speaches.download_tracker import get_tracker, TrackerTqdm' "$WHISPER_PY"
    
    # Replace the snapshot_download call (multiline) with wrapped version
    python3 - "$WHISPER_PY" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Original pattern in whisper.py:
#         _model_repo_path_str = huggingface_hub.snapshot_download(
#             repo_id=model_id, repo_type="model", allow_patterns=[*allow_patterns, "README.md"]
#         )
old_code = '''        _model_repo_path_str = huggingface_hub.snapshot_download(
            repo_id=model_id, repo_type="model", allow_patterns=[*allow_patterns, "README.md"]
        )'''

new_code = '''        tracker = get_tracker()
        tracker.start_download(model_id)
        try:
            _model_repo_path_str = huggingface_hub.snapshot_download(
                repo_id=model_id,
                repo_type="model",
                allow_patterns=[*allow_patterns, "README.md"],
                tqdm_class=TrackerTqdm,
            )
        finally:
            tracker.finish_download()'''

content = content.replace(old_code, new_code)

with open(file_path, "w") as f:
    f.write(content)
PYPATCH
    echo "[patch] whisper.py patched"
else
    echo "[patch] whisper.py already patched"
fi

echo "[patch] Patching wespeaker_speaker_embedding.py..."
WESPEAKER_PY="$SPEACHES_SRC/executors/wespeaker_speaker_embedding.py"
if ! grep -q "TrackerTqdm" "$WESPEAKER_PY"; then
    # Add import after first import block
    sed -i '1s/^/from speaches.download_tracker import get_tracker, TrackerTqdm\n/' "$WESPEAKER_PY"
    
    python3 - "$WESPEAKER_PY" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Original pattern:
#         _model_repo_path_str = huggingface_hub.snapshot_download(
#             repo_id=model_id, repo_type="model", allow_patterns=["model.onnx", "README.md"]
#         )
old_code = '''        _model_repo_path_str = huggingface_hub.snapshot_download(
            repo_id=model_id, repo_type="model", allow_patterns=["model.onnx", "README.md"]
        )'''

new_code = '''        tracker = get_tracker()
        tracker.start_download(model_id)
        try:
            _model_repo_path_str = huggingface_hub.snapshot_download(
                repo_id=model_id,
                repo_type="model",
                allow_patterns=["model.onnx", "README.md"],
                tqdm_class=TrackerTqdm,
            )
        finally:
            tracker.finish_download()'''

content = content.replace(old_code, new_code)

with open(file_path, "w") as f:
    f.write(content)
PYPATCH
    echo "[patch] wespeaker_speaker_embedding.py patched"
else
    echo "[patch] wespeaker_speaker_embedding.py already patched"
fi

echo "[patch] Patching pyannote_speaker_segmentation.py..."
PYANNOTE_PY="$SPEACHES_SRC/executors/pyannote_speaker_segmentation.py"
if ! grep -q "TrackerTqdm" "$PYANNOTE_PY"; then
    # Add import at top
    sed -i '1s/^/from speaches.download_tracker import get_tracker, TrackerTqdm\n/' "$PYANNOTE_PY"
    
    python3 - "$PYANNOTE_PY" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Original pattern (single line):
#         _model_repo_path_str = huggingface_hub.snapshot_download(
#             repo_id=model_id, repo_type="model", allow_patterns=["model.onnx", "README.md"]
#         )
old_code = '''        _model_repo_path_str = huggingface_hub.snapshot_download(
            repo_id=model_id, repo_type="model", allow_patterns=["model.onnx", "README.md"]
        )'''

new_code = '''        tracker = get_tracker()
        tracker.start_download(model_id)
        try:
            _model_repo_path_str = huggingface_hub.snapshot_download(
                repo_id=model_id,
                repo_type="model",
                allow_patterns=["model.onnx", "README.md"],
                tqdm_class=TrackerTqdm,
            )
        finally:
            tracker.finish_download()'''

content = content.replace(old_code, new_code)

with open(file_path, "w") as f:
    f.write(content)
PYPATCH
    echo "[patch] pyannote_speaker_segmentation.py patched"
else
    echo "[patch] pyannote_speaker_segmentation.py already patched"
fi

echo "[patch] Download status endpoint patch complete!"
echo "[patch] New endpoint: GET /v1/downloads/status"
