#!/usr/bin/env python3
"""Test imports after trace patch is applied."""

import subprocess

print("=== Applying trace patch ===")
result = subprocess.run(
    ["bash", "/patches/speaches-download-trace.sh"], capture_output=True, text=True
)
print(result.stdout)
if result.stderr:
    print("STDERR:", result.stderr)

print("\n=== Testing imports ===")

try:
    print("OK: snapshot_download")
except Exception as e:
    print(f"FAILED: snapshot_download - {e}")
    import traceback

    traceback.print_exc()

try:
    print("OK: http_get")
except Exception as e:
    print(f"FAILED: http_get - {e}")
    import traceback

    traceback.print_exc()

try:
    print("OK: _get_progress_bar_context")
except Exception as e:
    print(f"FAILED: _get_progress_bar_context - {e}")
    import traceback

    traceback.print_exc()

print("\n=== All imports tested ===")
