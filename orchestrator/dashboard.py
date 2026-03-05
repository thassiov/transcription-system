"""
Transcription Dashboard
Web UI to monitor transcription queue and progress
"""

import os
import re
import json
import shutil
import subprocess
import threading
from pathlib import Path
from datetime import datetime, timedelta
from typing import Optional
from dataclasses import dataclass, asdict
from flask import Flask, render_template_string, jsonify, request
import yaml

app = Flask(__name__)

# ---------------------------------------------------------------------------
# Duration cache - ffprobe results cached to disk
# ---------------------------------------------------------------------------

DURATION_CACHE_FILE = Path(os.environ.get('DURATION_CACHE', '/data/duration_cache.json'))
_duration_cache: dict = {}
_duration_cache_lock = threading.Lock()


def _load_duration_cache() -> None:
    """Load duration cache from disk."""
    global _duration_cache
    try:
        if DURATION_CACHE_FILE.exists():
            _duration_cache = json.loads(DURATION_CACHE_FILE.read_text())
    except Exception:
        _duration_cache = {}


def _save_duration_cache() -> None:
    """Save duration cache to disk."""
    try:
        DURATION_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        DURATION_CACHE_FILE.write_text(json.dumps(_duration_cache))
    except Exception:
        pass


def get_file_duration_ffprobe(file_path: Path) -> Optional[float]:
    """Get exact file duration using ffprobe with caching."""
    global _duration_cache
    path_str = str(file_path)

    with _duration_cache_lock:
        if path_str in _duration_cache:
            return _duration_cache[path_str]

    try:
        result = subprocess.run(
            ['ffprobe', '-v', 'quiet', '-show_entries', 'format=duration',
             '-of', 'default=noprint_wrappers=1:nokey=1', str(file_path)],
            capture_output=True, text=True, timeout=30
        )
        if result.returncode == 0 and result.stdout.strip():
            duration = float(result.stdout.strip())
            with _duration_cache_lock:
                _duration_cache[path_str] = duration
                _save_duration_cache()
            return duration
    except Exception:
        pass
    return None


_load_duration_cache()

# ---------------------------------------------------------------------------

app.config['MAX_CONTENT_LENGTH'] = 10 * 1024 * 1024 * 1024  # 10GB max upload

# Upload directory (separate volume with write permissions)
UPLOAD_DIR = Path(os.environ.get('UPLOAD_DIR', '/uploads'))

# M21: max disk usage for uploads (default 50GB, configurable via env)
UPLOAD_DISK_QUOTA_BYTES = int(os.environ.get('UPLOAD_DISK_QUOTA_GB', '50')) * 1024 ** 3

# Reference to orchestrator instance (set by watcher.py main)
# Used by API endpoints that need to interact with orchestrator state
_orchestrator = None


def set_orchestrator(orch) -> None:
    """Set the orchestrator instance for API access."""
    global _orchestrator
    _orchestrator = orch


# Shared state (updated by orchestrator)
class DashboardState:
    def __init__(self):
        self.lock = threading.Lock()
        self._state = {
            "current_file": None,
            "current_job_id": None,  # v2: Job ID from database
            "current_progress": 0,
            "current_start_time": None,
            "current_duration": None,
            "pending_files": [],
            "completed_files": [],
            "failed_files": [],
            "server_status": {},
            "last_update": None,
            # Upload/processing tracking
            "upload_bytes_sent": 0,
            "upload_bytes_total": 0,
            "whisper_state": None,    # idle | receiving | processing
            "whisper_stage": None,    # loading | transcribing | aligning | diarizing
            # v2: Database queue stats
            "queue_stats": None,      # {pending, processing, completed, failed, cancelled}
            "database_available": False,
        }

    def update(self, **kwargs):
        with self.lock:
            self._state.update(kwargs)
            self._state["last_update"] = datetime.now().isoformat()

    def get(self):
        with self.lock:
            return self._state.copy()

# Global state instance
state = DashboardState()

# Metrics counters for Prometheus
metrics_lock = threading.Lock()
metrics = {
    "files_discovered_total": 0,
    "files_sent_total": 0,
    "files_completed_total": 0,
    "files_failed_total": 0,
    "bytes_sent_total": 0,
    "audio_seconds_total": 0.0,
}


def get_file_duration_estimate(file_path: Path) -> Optional[float]:
    """Estimate duration from file size (rough: 1GB ≈ 1 hour for typical video)"""
    try:
        size_gb = file_path.stat().st_size / (1024**3)
        return size_gb * 3600  # rough estimate
    except Exception:
        return None


def get_file_duration(file_path: Path) -> Optional[float]:
    """Get file duration - tries ffprobe first, falls back to estimate."""
    duration = get_file_duration_ffprobe(file_path)
    if duration is not None:
        return duration
    return get_file_duration_estimate(file_path)


def _sanitize_filename(filename: str) -> str:
    """
    M20: Preserve non-ASCII characters (e.g. Portuguese filenames like reunião_2026-02.mp4).
    werkzeug's secure_filename() strips non-ASCII entirely — silently corrupting filenames.
    Instead: strip path separators and null bytes, collapse whitespace, keep everything else.
    """
    # Remove path components and null bytes
    name = Path(filename).name
    name = name.replace('\x00', '')
    # Replace path separators that could remain
    name = name.replace('/', '_').replace('\\', '_')
    # Collapse leading dots (hidden files) to be safe
    name = name.lstrip('.')
    # Collapse runs of whitespace to single underscore
    name = re.sub(r'\s+', '_', name)
    # If the name collapsed to nothing, fall back to a timestamp
    if not name or name in ('.', '..'):
        name = f"upload_{datetime.now().strftime('%Y%m%d_%H%M%S')}"
    return name


def _upload_dir_used_bytes() -> int:
    """Return total bytes currently used in the upload directory."""
    if not UPLOAD_DIR.exists():
        return 0
    return sum(f.stat().st_size for f in UPLOAD_DIR.rglob('*') if f.is_file())


def scan_directory_status(config: dict) -> dict:
    """Scan directories and return current status"""
    watch_config = config.get("watch", {})
    directories = watch_config.get("directories") or []
    extensions = watch_config.get("extensions", [".mp4", ".mkv", ".webm"])
    marker_ext = config.get("processing", {}).get("marker_extension", ".transcribed")

    pending = []
    completed = []

    for dir_path in directories:
        dir_path = Path(dir_path)
        if not dir_path.exists():
            continue

        for ext in extensions:
            for file_path in dir_path.rglob(f"*{ext}"):
                marker_path = file_path.with_suffix(file_path.suffix + marker_ext)
                json_path = file_path.with_suffix(".json")

                # Skip files that were deleted between glob and stat
                try:
                    stat = file_path.stat()
                except OSError:
                    continue

                file_info = {
                    "name": file_path.name,
                    "path": str(file_path),
                    "size_mb": round(stat.st_size / (1024**2), 1),
                    "modified": datetime.fromtimestamp(stat.st_mtime).isoformat()
                }

                if marker_path.exists():
                    # Load completion info from marker
                    try:
                        marker_data = yaml.safe_load(marker_path.read_text())
                        file_info["completed_at"] = marker_data.get("processed_at")
                        file_info["duration"] = marker_data.get("duration")
                        file_info["processing_time"] = marker_data.get("processing_time")
                        file_info["speakers"] = marker_data.get("speakers", [])
                    except Exception:
                        pass
                    completed.append(file_info)
                else:
                    # Get duration via ffprobe (cached) or estimate
                    file_info["duration"] = get_file_duration(file_path)
                    pending.append(file_info)

    # Sort by date
    pending.sort(key=lambda x: x.get("modified", ""), reverse=True)
    completed.sort(key=lambda x: x.get("completed_at", ""), reverse=True)

    return {
        "pending": pending,
        "completed": completed[:50],  # Last 50 completed
        "pending_count": len(pending),
        "completed_count": len(completed)
    }


DASHBOARD_HTML = """
<!DOCTYPE html>
<html lang="en">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Transcription Dashboard</title>
    <style>
        :root {
            --bg-primary: #0f1419;
            --bg-secondary: #1a1f26;
            --bg-tertiary: #242b33;
            --text-primary: #e6edf3;
            --text-secondary: #8b949e;
            --accent: #58a6ff;
            --success: #3fb950;
            --warning: #d29922;
            --error: #f85149;
        }

        * {
            margin: 0;
            padding: 0;
            box-sizing: border-box;
        }

        body {
            font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Oxygen, Ubuntu, sans-serif;
            background: var(--bg-primary);
            color: var(--text-primary);
            min-height: 100vh;
            padding: 20px;
        }

        .container {
            max-width: 1200px;
            margin: 0 auto;
        }

        header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 24px;
            padding-bottom: 16px;
            border-bottom: 1px solid var(--bg-tertiary);
        }

        h1 {
            font-size: 24px;
            font-weight: 600;
            display: flex;
            align-items: center;
            gap: 10px;
        }

        .status-badge {
            display: inline-flex;
            align-items: center;
            gap: 6px;
            padding: 4px 12px;
            border-radius: 20px;
            font-size: 14px;
            background: var(--bg-tertiary);
        }

        .status-badge.online {
            background: rgba(63, 185, 80, 0.15);
            color: var(--success);
        }

        .status-badge.offline {
            background: rgba(248, 81, 73, 0.15);
            color: var(--error);
        }

        .status-dot {
            width: 8px;
            height: 8px;
            border-radius: 50%;
            background: currentColor;
        }

        .stats-grid {
            display: grid;
            grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
            gap: 16px;
            margin-bottom: 24px;
        }

        .stat-card {
            background: var(--bg-secondary);
            border-radius: 12px;
            padding: 20px;
        }

        .stat-label {
            font-size: 14px;
            color: var(--text-secondary);
            margin-bottom: 8px;
        }

        .stat-value {
            font-size: 32px;
            font-weight: 600;
        }

        .stat-subtext {
            font-size: 13px;
            color: var(--text-secondary);
            margin-top: 4px;
        }

        .card {
            background: var(--bg-secondary);
            border-radius: 12px;
            padding: 20px;
            margin-bottom: 20px;
        }

        .card-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            margin-bottom: 16px;
        }

        .card-title {
            font-size: 16px;
            font-weight: 600;
            display: flex;
            align-items: center;
            gap: 8px;
        }

        .progress-container {
            margin: 16px 0;
        }

        .progress-bar {
            height: 8px;
            background: var(--bg-tertiary);
            border-radius: 4px;
            overflow: hidden;
        }

        .progress-fill {
            height: 100%;
            background: var(--accent);
            border-radius: 4px;
            transition: width 0.5s ease;
        }

        .progress-text {
            display: flex;
            justify-content: space-between;
            margin-top: 8px;
            font-size: 14px;
            color: var(--text-secondary);
        }

        .file-list {
            list-style: none;
        }

        .file-item {
            display: flex;
            align-items: center;
            padding: 12px;
            border-radius: 8px;
            margin-bottom: 8px;
            background: var(--bg-tertiary);
            gap: 12px;
        }

        .file-item:last-child {
            margin-bottom: 0;
        }

        .file-icon {
            width: 40px;
            height: 40px;
            border-radius: 8px;
            display: flex;
            align-items: center;
            justify-content: center;
            font-size: 18px;
            flex-shrink: 0;
        }

        .file-icon.pending {
            background: rgba(210, 153, 34, 0.15);
        }

        .file-icon.completed {
            background: rgba(63, 185, 80, 0.15);
        }

        .file-icon.processing {
            background: rgba(88, 166, 255, 0.15);
        }

        .file-info {
            flex: 1;
            min-width: 0;
        }

        .file-name {
            font-weight: 500;
            white-space: nowrap;
            overflow: hidden;
            text-overflow: ellipsis;
        }

        .file-meta {
            font-size: 13px;
            color: var(--text-secondary);
            margin-top: 2px;
        }

        .file-status {
            flex-shrink: 0;
            text-align: right;
        }

        .empty-state {
            text-align: center;
            padding: 40px;
            color: var(--text-secondary);
        }

        .gpu-info {
            display: flex;
            gap: 20px;
            font-size: 14px;
            color: var(--text-secondary);
        }

        .gpu-info span {
            display: flex;
            align-items: center;
            gap: 6px;
        }

        @keyframes pulse {
            0%, 100% { opacity: 1; }
            50% { opacity: 0.5; }
        }

        .processing .file-icon {
            animation: pulse 2s infinite;
        }

        .refresh-indicator {
            font-size: 12px;
            color: var(--text-secondary);
        }

        .upload-zone {
            border: 2px dashed var(--bg-tertiary);
            border-radius: 12px;
            padding: 40px;
            text-align: center;
            cursor: pointer;
            transition: all 0.2s ease;
            margin-bottom: 16px;
        }

        .upload-zone:hover, .upload-zone.dragover {
            border-color: var(--accent);
            background: rgba(88, 166, 255, 0.05);
        }

        .upload-zone.uploading {
            border-color: var(--warning);
            background: rgba(210, 153, 34, 0.05);
        }

        .upload-icon {
            font-size: 48px;
            margin-bottom: 16px;
        }

        .upload-text {
            font-size: 16px;
            margin-bottom: 8px;
        }

        .upload-hint {
            font-size: 13px;
            color: var(--text-secondary);
        }

        .upload-progress {
            margin-top: 16px;
            display: none;
        }

        .upload-progress.active {
            display: block;
        }

        .upload-file-name {
            font-size: 14px;
            margin-bottom: 8px;
            color: var(--text-secondary);
        }

        .upload-result {
            margin-top: 16px;
            padding: 12px;
            border-radius: 8px;
            display: none;
        }

        .upload-result.success {
            display: block;
            background: rgba(63, 185, 80, 0.15);
            color: var(--success);
        }

        .upload-result.error {
            display: block;
            background: rgba(248, 81, 73, 0.15);
            color: var(--error);
        }

        .two-columns {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 20px;
        }

        @media (max-width: 768px) {
            .two-columns {
                grid-template-columns: 1fr;
            }
        }
    </style>
</head>
<body>
    <div class="container">
        <header>
            <h1>📊 Transcription Dashboard</h1>
            <div>
                <span class="status-badge" id="server-status">
                    <span class="status-dot"></span>
                    <span>Checking...</span>
                </span>
            </div>
        </header>

        <div class="stats-grid">
            <div class="stat-card">
                <div class="stat-label">Pending</div>
                <div class="stat-value" id="pending-count">-</div>
                <div class="stat-subtext" id="pending-duration">-</div>
            </div>
            <div class="stat-card">
                <div class="stat-label">Completed</div>
                <div class="stat-value" id="completed-count">-</div>
                <div class="stat-subtext" id="completed-today">-</div>
            </div>
            <div class="stat-card">
                <div class="stat-label">Failed</div>
                <div class="stat-value" id="failed-count">0</div>
                <div class="stat-subtext">-</div>
            </div>
            <div class="stat-card">
                <div class="stat-label">Total Progress</div>
                <div class="stat-value" id="total-progress">-%</div>
                <div class="stat-subtext" id="eta">-</div>
            </div>
        </div>

        <div class="card">
            <div class="card-header">
                <span class="card-title">📤 Upload File</span>
            </div>
            <div class="upload-zone" id="upload-zone">
                <div class="upload-icon">📁</div>
                <div class="upload-text">Drop audio/video file here or click to browse</div>
                <div class="upload-hint">Supports: MP4, MKV, WebM, MOV, AVI, M4A, MP3, WAV, FLAC, OGG (max 10GB)</div>
                <input type="file" id="file-input" style="display: none" accept=".mp4,.mkv,.webm,.mov,.avi,.m4a,.mp3,.wav,.flac,.ogg">
            </div>
            <div class="upload-progress" id="upload-progress">
                <div class="upload-file-name" id="upload-file-name">-</div>
                <div class="progress-bar">
                    <div class="progress-fill" id="upload-progress-bar" style="width: 0%"></div>
                </div>
                <div class="progress-text">
                    <span id="upload-percent">0%</span>
                    <span id="upload-size">-</span>
                </div>
            </div>
            <div class="upload-result" id="upload-result"></div>
        </div>

        <div class="card" id="current-card" style="display: none;">
            <div class="card-header">
                <span class="card-title">🔄 Currently Processing</span>
                <span class="refresh-indicator" id="last-update">-</span>
            </div>
            <div class="file-item processing">
                <div class="file-icon processing">📄</div>
                <div class="file-info">
                    <div class="file-name" id="current-file">-</div>
                    <div class="file-meta" id="current-meta">-</div>
                </div>
            </div>
            <div class="progress-container">
                <div class="progress-bar">
                    <div class="progress-fill" id="current-progress" style="width: 0%"></div>
                </div>
                <div class="progress-text">
                    <span id="current-elapsed">-</span>
                    <span id="current-eta">-</span>
                </div>
            </div>
        </div>

        <div class="card" id="idle-card" style="display: none;">
            <div class="card-header">
                <span class="card-title">😴 Idle</span>
            </div>
            <div class="empty-state">
                No files currently processing. Waiting for new recordings...
            </div>
        </div>

        <div class="two-columns">
            <div class="card">
                <div class="card-header">
                    <span class="card-title">⏳ Queue</span>
                    <span class="refresh-indicator" id="queue-count">-</span>
                </div>
                <ul class="file-list" id="pending-list">
                    <li class="empty-state">No files in queue</li>
                </ul>
            </div>

            <div class="card">
                <div class="card-header">
                    <span class="card-title">✅ Recently Completed</span>
                </div>
                <ul class="file-list" id="completed-list">
                    <li class="empty-state">No completed files yet</li>
                </ul>
            </div>
        </div>

        <div class="card">
            <div class="card-header">
                <span class="card-title">🖥️ Server Info</span>
            </div>
            <div class="gpu-info" id="gpu-info">
                <span>Loading...</span>
            </div>
        </div>
    </div>

    <script>
        function formatDuration(seconds) {
            if (!seconds) return '-';
            const h = Math.floor(seconds / 3600);
            const m = Math.floor((seconds % 3600) / 60);
            if (h > 0) return `${h}h ${m}m`;
            return `${m}m`;
        }

        function formatTimeAgo(isoString) {
            if (!isoString) return '-';
            const date = new Date(isoString);
            const now = new Date();
            const diff = (now - date) / 1000;

            if (diff < 60) return 'just now';
            if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
            if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
            return `${Math.floor(diff / 86400)}d ago`;
        }

        function formatSize(mb) {
            if (mb >= 1024) return `${(mb / 1024).toFixed(1)} GB`;
            return `${mb} MB`;
        }

        function updateDashboard(data) {
            // Server status
            const statusBadge = document.getElementById('server-status');
            const serverOnline = data.server_status?.status === 'ok';
            statusBadge.className = `status-badge ${serverOnline ? 'online' : 'offline'}`;
            statusBadge.innerHTML = `
                <span class="status-dot"></span>
                <span>${serverOnline ? 'Online' : 'Offline'}</span>
            `;

            // Stats
            document.getElementById('pending-count').textContent = data.pending_count || 0;
            document.getElementById('completed-count').textContent = data.completed_count || 0;
            document.getElementById('failed-count').textContent = data.failed_files?.length || 0;

            // Calculate total progress
            const total = (data.pending_count || 0) + (data.completed_count || 0);
            const progress = total > 0 ? Math.round((data.completed_count / total) * 100) : 0;
            document.getElementById('total-progress').textContent = `${progress}%`;

            // Pending duration estimate
            const pendingHours = data.pending?.reduce((sum, f) => sum + (f.estimated_duration || 3600), 0) / 3600;
            document.getElementById('pending-duration').textContent = pendingHours > 0 ? `~${pendingHours.toFixed(1)} hours of audio` : '-';

            // ETA (rough: 8 min processing per hour of audio)
            const etaHours = pendingHours * (10/60);
            document.getElementById('eta').textContent = etaHours > 0 ? `ETA: ~${etaHours.toFixed(1)} hours` : '-';

            // Current processing
            const currentCard = document.getElementById('current-card');
            const idleCard = document.getElementById('idle-card');

            if (data.current_file) {
                currentCard.style.display = 'block';
                idleCard.style.display = 'none';
                document.getElementById('current-file').textContent = data.current_file;
                document.getElementById('current-meta').textContent = `Duration: ${formatDuration(data.current_duration)}`;
                document.getElementById('current-progress').style.width = `${data.current_progress || 0}%`;
                document.getElementById('current-elapsed').textContent = `${data.current_progress || 0}% complete`;
            } else {
                currentCard.style.display = 'none';
                idleCard.style.display = 'block';
            }

            // Pending list
            const pendingList = document.getElementById('pending-list');
            if (data.pending?.length > 0) {
                pendingList.innerHTML = data.pending.slice(0, 10).map(f => `
                    <li class="file-item">
                        <div class="file-icon pending">⏳</div>
                        <div class="file-info">
                            <div class="file-name">${f.name}</div>
                            <div class="file-meta">${formatSize(f.size_mb)} • ${formatTimeAgo(f.modified)}</div>
                        </div>
                    </li>
                `).join('');
                if (data.pending.length > 10) {
                    pendingList.innerHTML += `<li class="empty-state">... and ${data.pending.length - 10} more</li>`;
                }
            } else {
                pendingList.innerHTML = '<li class="empty-state">No files in queue</li>';
            }
            document.getElementById('queue-count').textContent = `${data.pending?.length || 0} files`;

            // Completed list
            const completedList = document.getElementById('completed-list');
            if (data.completed?.length > 0) {
                completedList.innerHTML = data.completed.slice(0, 10).map(f => `
                    <li class="file-item">
                        <div class="file-icon completed">✅</div>
                        <div class="file-info">
                            <div class="file-name">${f.name}</div>
                            <div class="file-meta">${formatDuration(f.duration)} • ${f.speakers?.length || 0} speakers</div>
                        </div>
                        <div class="file-status">
                            <div>${formatTimeAgo(f.completed_at)}</div>
                        </div>
                    </li>
                `).join('');
            } else {
                completedList.innerHTML = '<li class="empty-state">No completed files yet</li>';
            }

            // GPU info
            const gpuInfo = document.getElementById('gpu-info');
            if (data.server_status?.gpu) {
                gpuInfo.innerHTML = `
                    <span>🎮 ${data.server_status.gpu}</span>
                    <span>💾 VRAM: ${data.server_status.vram_free} / ${data.server_status.vram_total}</span>
                    <span>🤖 Model: ${data.server_status.model}</span>
                `;
            }

            // Last update
            document.getElementById('last-update').textContent = `Updated: ${formatTimeAgo(data.last_update)}`;
        }

        async function fetchStatus() {
            try {
                const response = await fetch('/api/status');
                const data = await response.json();
                updateDashboard(data);
            } catch (error) {
                console.error('Failed to fetch status:', error);
            }
        }

        // Initial fetch
        fetchStatus();

        // Auto-refresh every 5 seconds
        setInterval(fetchStatus, 5000);

        // File upload handling
        const uploadZone = document.getElementById('upload-zone');
        const fileInput = document.getElementById('file-input');
        const uploadProgress = document.getElementById('upload-progress');
        const uploadResult = document.getElementById('upload-result');

        uploadZone.addEventListener('click', () => fileInput.click());

        uploadZone.addEventListener('dragover', (e) => {
            e.preventDefault();
            uploadZone.classList.add('dragover');
        });

        uploadZone.addEventListener('dragleave', () => {
            uploadZone.classList.remove('dragover');
        });

        uploadZone.addEventListener('drop', (e) => {
            e.preventDefault();
            uploadZone.classList.remove('dragover');
            const files = e.dataTransfer.files;
            if (files.length > 0) {
                uploadFile(files[0]);
            }
        });

        fileInput.addEventListener('change', () => {
            if (fileInput.files.length > 0) {
                uploadFile(fileInput.files[0]);
            }
        });

        function uploadFile(file) {
            const formData = new FormData();
            formData.append('file', file);

            // Show progress
            uploadZone.classList.add('uploading');
            uploadProgress.classList.add('active');
            uploadResult.className = 'upload-result';
            uploadResult.textContent = '';
            document.getElementById('upload-file-name').textContent = file.name;
            document.getElementById('upload-size').textContent = formatSize(file.size / (1024 * 1024));

            const xhr = new XMLHttpRequest();
            xhr.open('POST', '/api/upload', true);

            xhr.upload.onprogress = (e) => {
                if (e.lengthComputable) {
                    const percent = Math.round((e.loaded / e.total) * 100);
                    document.getElementById('upload-progress-bar').style.width = percent + '%';
                    document.getElementById('upload-percent').textContent = percent + '%';
                }
            };

            xhr.onload = () => {
                uploadZone.classList.remove('uploading');
                uploadProgress.classList.remove('active');

                try {
                    const response = JSON.parse(xhr.responseText);
                    if (xhr.status === 200 && response.success) {
                        uploadResult.className = 'upload-result success';
                        uploadResult.textContent = `✓ ${response.filename} queued for transcription (${response.size_mb} MB)`;
                        // Refresh status to show new file in queue
                        setTimeout(fetchStatus, 1000);
                    } else {
                        uploadResult.className = 'upload-result error';
                        uploadResult.textContent = `✗ ${response.error || 'Upload failed'}`;
                    }
                } catch (e) {
                    uploadResult.className = 'upload-result error';
                    uploadResult.textContent = '✗ Upload failed: Invalid response';
                }

                // Reset file input
                fileInput.value = '';
            };

            xhr.onerror = () => {
                uploadZone.classList.remove('uploading');
                uploadProgress.classList.remove('active');
                uploadResult.className = 'upload-result error';
                uploadResult.textContent = '✗ Upload failed: Network error';
                fileInput.value = '';
            };

            xhr.send(formData);
        }
    </script>
</body>
</html>
"""


@app.route('/')
def dashboard():
    """Serve dashboard page"""
    return render_template_string(DASHBOARD_HTML)


@app.route('/api/status')
def api_status():
    """Get current status as JSON"""
    return jsonify(state.get())


@app.route('/api/health')
def api_health():
    """Health check"""
    return jsonify({"status": "ok"})


@app.route('/api/upload', methods=['POST'])
def api_upload():
    """Upload a file for transcription"""
    if 'file' not in request.files:
        return jsonify({"success": False, "error": "No file provided"}), 400

    file = request.files['file']
    if not file.filename:
        return jsonify({"success": False, "error": "No file selected"}), 400

    # Validate extension
    allowed_extensions = {'.mp4', '.mkv', '.webm', '.mov', '.avi', '.m4a', '.mp3', '.wav', '.flac', '.ogg'}
    ext = Path(file.filename).suffix.lower()
    if ext not in allowed_extensions:
        return jsonify({
            "success": False,
            "error": f"Invalid file type '{ext}'. Allowed: {', '.join(sorted(allowed_extensions))}"
        }), 400

    # M21: Check disk quota before accepting upload
    content_length = request.content_length or 0
    used_bytes = _upload_dir_used_bytes()
    if used_bytes + content_length > UPLOAD_DISK_QUOTA_BYTES:
        quota_gb = UPLOAD_DISK_QUOTA_BYTES / 1024 ** 3
        used_gb = used_bytes / 1024 ** 3
        return jsonify({
            "success": False,
            "error": f"Upload directory is full ({used_gb:.1f}/{quota_gb:.0f} GB used). "
                     f"Remove completed files to free space."
        }), 507  # 507 Insufficient Storage

    # Create upload directory if needed
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    # M20: Use path sanitization that preserves non-ASCII characters
    # (werkzeug's secure_filename strips them entirely, mangling Portuguese filenames)
    filename = _sanitize_filename(file.filename)

    # Add timestamp if file exists to avoid overwriting
    dest_path = UPLOAD_DIR / filename
    if dest_path.exists():
        stem = Path(filename).stem
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = f"{stem}_{timestamp}{ext}"
        dest_path = UPLOAD_DIR / filename

    file.save(dest_path)

    return jsonify({
        "success": True,
        "filename": filename,
        "path": str(dest_path),
        "size_mb": round(dest_path.stat().st_size / (1024**2), 1),
        "message": "File queued for transcription"
    })


@app.route('/api/queue', methods=['GET'])
def api_queue():
    """Get current queue status"""
    return jsonify(state.get())


@app.route('/api/cache/flush', methods=['POST'])
def api_flush_cache():
    """Flush the orchestrator's in-memory processed files cache.
    
    This allows files to be reprocessed even if they were previously completed.
    Useful for testing or when you want to regenerate transcriptions.
    
    Query params:
        files: Comma-separated list of filenames to clear (optional)
               If not provided, clears the entire cache.
    """
    if _orchestrator is None:
        return jsonify({
            "success": False,
            "error": "Orchestrator not initialized"
        }), 503
    
    files_param = request.args.get('files')
    
    if files_param:
        # Clear specific files
        filenames = [f.strip() for f in files_param.split(',')]
        cleared = []
        for fn in filenames:
            # Try to remove with and without path
            if fn in _orchestrator.processed_files:
                _orchestrator.processed_files.discard(fn)
                cleared.append(fn)
            # Also try matching just the basename
            to_remove = [p for p in _orchestrator.processed_files if Path(p).name == fn]
            for p in to_remove:
                _orchestrator.processed_files.discard(p)
                cleared.append(p)
        
        return jsonify({
            "success": True,
            "cleared": cleared,
            "remaining": len(_orchestrator.processed_files)
        })
    else:
        # Clear entire cache
        count = len(_orchestrator.processed_files)
        _orchestrator.processed_files.clear()
        return jsonify({
            "success": True,
            "cleared_count": count,
            "message": "All processed files cache cleared"
        })


@app.route('/api/cache', methods=['GET'])
def api_cache_status():
    """Get current cache status."""
    if _orchestrator is None:
        return jsonify({
            "success": False,
            "error": "Orchestrator not initialized"
        }), 503
    
    return jsonify({
        "success": True,
        "processed_count": len(_orchestrator.processed_files),
        "in_flight_count": len(_orchestrator._in_flight),
        "processed_files": sorted(_orchestrator.processed_files)[-50:]  # Last 50
    })


@app.route('/metrics', methods=['GET'])
def prometheus_metrics():
    """Prometheus metrics endpoint"""
    from flask import Response

    current = state.get()
    pending_files = current.get("pending_files", [])
    pending_count = len(pending_files)
    queue_bytes_total = sum(f.get('size_mb', 0) * 1024 * 1024 for f in pending_files)
    queue_duration_total = sum(f.get('duration', 0) or 0 for f in pending_files)

    with metrics_lock:
        lines = [
            "# HELP orchestrator_files_discovered_total Files found in watch directories",
            "# TYPE orchestrator_files_discovered_total counter",
            f"orchestrator_files_discovered_total {metrics['files_discovered_total']}",
            "",
            "# HELP orchestrator_files_queued Current queue depth",
            "# TYPE orchestrator_files_queued gauge",
            f"orchestrator_files_queued {pending_count}",
            "",
            "# HELP orchestrator_queue_bytes_total Total size of queued files in bytes",
            "# TYPE orchestrator_queue_bytes_total gauge",
            f"orchestrator_queue_bytes_total {int(queue_bytes_total)}",
            "",
            "# HELP orchestrator_queue_duration_seconds Total duration of queued files in seconds",
            "# TYPE orchestrator_queue_duration_seconds gauge",
            f"orchestrator_queue_duration_seconds {queue_duration_total:.2f}",
            "",
            "# HELP orchestrator_files_sent_total Files sent to whisper server",
            "# TYPE orchestrator_files_sent_total counter",
            f"orchestrator_files_sent_total {metrics['files_sent_total']}",
            "",
            "# HELP orchestrator_files_completed_total Successfully processed files",
            "# TYPE orchestrator_files_completed_total counter",
            f"orchestrator_files_completed_total {metrics['files_completed_total']}",
            "",
            "# HELP orchestrator_files_failed_total Failed files",
            "# TYPE orchestrator_files_failed_total counter",
            f"orchestrator_files_failed_total {metrics['files_failed_total']}",
            "",
            "# HELP orchestrator_bytes_sent_total Bytes sent to whisper server",
            "# TYPE orchestrator_bytes_sent_total counter",
            f"orchestrator_bytes_sent_total {metrics['bytes_sent_total']}",
            "",
            "# HELP orchestrator_audio_seconds_total Total audio seconds processed",
            "# TYPE orchestrator_audio_seconds_total counter",
            f"orchestrator_audio_seconds_total {metrics['audio_seconds_total']:.2f}",
            "",
            "# HELP orchestrator_currently_processing Is orchestrator currently processing a file",
            "# TYPE orchestrator_currently_processing gauge",
            f"orchestrator_currently_processing {1 if current.get('current_file') else 0}",
            "",
            "# HELP orchestrator_current_duration_seconds Duration of current file in seconds",
            "# TYPE orchestrator_current_duration_seconds gauge",
            f"orchestrator_current_duration_seconds {current.get('current_duration') or 0:.2f}",
            "",
        ]

    return Response("\n".join(lines) + "\n", mimetype="text/plain")


def run_dashboard(host='0.0.0.0', port=8080):
    """Run dashboard server"""
    app.run(host=host, port=port, threaded=True)


def update_state(**kwargs):
    """Update dashboard state (called from orchestrator)"""
    state.update(**kwargs)


# Allow importing state updater
__all__ = ['run_dashboard', 'update_state', 'state', 'scan_directory_status', 'metrics', 'metrics_lock']
