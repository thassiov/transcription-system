#!/bin/sh
# M11: chown /data so appuser can write metrics.json and errors.json
# /data is a Docker named volume, mounted as root at container start
chown -R appuser:appuser /data 2>/dev/null || true
exec gosu appuser "$@"
