#!/usr/bin/env python3
"""
Simple HTTP server that reports speaches initialization status.

Runs on port 8001 during startup, serves:
  GET /status -> {"status": "initializing|ready", "step": "...", "progress": {...}}

The startup script updates /tmp/speaches-status.json as it progresses.
"""

import http.server
import json
import os
import socketserver
import sys
from pathlib import Path

PORT = 8001
STATUS_FILE = Path("/tmp/speaches-status.json")

class StatusHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Suppress request logging
        pass
    
    def do_GET(self):
        if self.path == "/status":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            
            if STATUS_FILE.exists():
                status = STATUS_FILE.read_text()
            else:
                status = json.dumps({
                    "status": "initializing",
                    "step": "starting",
                    "message": "Speaches startup beginning"
                })
            
            self.wfile.write(status.encode())
        else:
            self.send_response(404)
            self.end_headers()

def main():
    with socketserver.TCPServer(("", PORT), StatusHandler) as httpd:
        print(f"[status-server] Listening on port {PORT}", flush=True)
        httpd.serve_forever()

if __name__ == "__main__":
    main()
