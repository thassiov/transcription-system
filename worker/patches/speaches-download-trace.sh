#!/bin/bash
# Diagnostic patch to trace model download flow in speaches
#
# This adds print statements to understand:
# 1. When download_model_files is called (speaches executors)
# 2. When snapshot_download is called (huggingface_hub)
# 3. When http_get is called (huggingface_hub - per file)
# 4. When tqdm progress updates happen

set -e
echo "[trace] Adding diagnostic tracing to model download flow..."

# 1. Patch the HuggingFace _snapshot_download.py to trace snapshot_download
HF_SNAPSHOT="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/huggingface_hub/_snapshot_download.py"

python3 - "$HF_SNAPSHOT" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Add trace at the start of snapshot_download function
old = '''def snapshot_download(
    repo_id: str,'''

new = '''def snapshot_download(
    repo_id: str,'''

# Find the function body start and add print
# Look for the line after all the args
if "# At this stage, internet connection is up" in content:
    content = content.replace(
        "# At this stage, internet connection is up and running",
        '''print(f"[TRACE snapshot_download] Starting download for {repo_id}", flush=True)
    # At this stage, internet connection is up and running'''
    )

# Add trace before thread_map call - DON'T consume the generator!
if "thread_map(" in content and "[TRACE snapshot_download] Starting thread_map" not in content:
    content = content.replace(
        "thread_map(",
        '''print(f"[TRACE snapshot_download] Starting thread_map, tqdm_class={tqdm_class}", flush=True)
        thread_map('''
    )

with open(file_path, "w") as f:
    f.write(content)

print("[trace] Patched _snapshot_download.py")
PYPATCH

# 2. Patch huggingface_hub file_download.py to trace http_get
HF_DOWNLOAD="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/huggingface_hub/file_download.py"

python3 - "$HF_DOWNLOAD" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Add trace at start of http_get
if "def http_get(" in content and "[TRACE http_get]" not in content:
    content = content.replace(
        '''def http_get(
    url: str,
    temp_file: BinaryIO,''',
        '''def http_get(
    url: str,
    temp_file: BinaryIO,'''
    )
    
    # Find where the function body really starts (after docstring)
    # Add after the first request is made
    content = content.replace(
        "hf_raise_for_status(r)",
        '''hf_raise_for_status(r)
    print(f"[TRACE http_get] Downloading {displayed_filename or url[-50:]}, expected_size={expected_size}", flush=True)'''
    )

# Add trace for progress updates
if "progress.update(len(chunk))" in content and "[TRACE http_get chunk]" not in content:
    content = content.replace(
        "progress.update(len(chunk))",
        '''progress.update(len(chunk))
                    # print(f"[TRACE http_get chunk] {len(chunk)} bytes", flush=True)  # Too noisy'''
    )

with open(file_path, "w") as f:
    f.write(content)

print("[trace] Patched file_download.py")
PYPATCH

# 3. Patch huggingface_hub tqdm utils to trace progress bar creation
HF_TQDM="/home/ubuntu/speaches/.venv/lib/python3.12/site-packages/huggingface_hub/utils/tqdm.py"

python3 - "$HF_TQDM" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Add trace to _get_progress_bar_context
if "def _get_progress_bar_context(" in content and "[TRACE _get_progress_bar_context]" not in content:
    content = content.replace(
        '''def _get_progress_bar_context(
    *,
    desc: str,''',
        '''def _get_progress_bar_context(
    *,
    desc: str,'''
    )
    
    # Add print after the function signature parsing
    content = content.replace(
        "if _tqdm_bar is not None:",
        '''print(f"[TRACE _get_progress_bar_context] desc={desc}, total={total}, name={name}", flush=True)
    if _tqdm_bar is not None:'''
    )

with open(file_path, "w") as f:
    f.write(content)

print("[trace] Patched tqdm.py")
PYPATCH

# 4. Patch speaches whisper executor to trace download_model_files
WHISPER_PY="/home/ubuntu/speaches/src/speaches/executors/whisper.py"

python3 - "$WHISPER_PY" << 'PYPATCH'
import sys
file_path = sys.argv[1]

with open(file_path, "r") as f:
    content = f.read()

# Add trace at start of download_model_files
if "def download_model_files(self, model_id: str)" in content and "[TRACE download_model_files]" not in content:
    content = content.replace(
        "def download_model_files(self, model_id: str) -> None:",
        '''def download_model_files(self, model_id: str) -> None:
        print(f"[TRACE download_model_files] whisper.py called with model_id={model_id}", flush=True)'''
    )

# Add trace after snapshot_download
if "_model_repo_path_str = huggingface_hub.snapshot_download(" in content:
    # Find where the call ends and add trace after
    content = content.replace(
        '''_model_repo_path_str = huggingface_hub.snapshot_download(
            repo_id=model_id, repo_type="model", allow_patterns=[*allow_patterns, "README.md"]
        )''',
        '''_model_repo_path_str = huggingface_hub.snapshot_download(
            repo_id=model_id, repo_type="model", allow_patterns=[*allow_patterns, "README.md"]
        )
        print(f"[TRACE download_model_files] whisper.py snapshot_download completed, path={_model_repo_path_str}", flush=True)'''
    )

with open(file_path, "w") as f:
    f.write(content)

print("[trace] Patched whisper.py")
PYPATCH

echo "[trace] All diagnostic patches applied!"
echo "[trace] Run the container and watch logs with: docker logs -f speaches"
