#!/usr/bin/env python3
"""Tiny HTTP server for Chromium dump-dom smoke (volatile compose)."""

from __future__ import annotations

import os
import sys
import threading
import time
import urllib.request

import uvicorn

from double_miroir.adapters.http.app import create_app
from double_miroir.app.compose import compose_service


def main() -> int:
    os.environ.setdefault("DM_ALLOW_PLAIN_PASSWORD", "1")
    port = int(os.environ.get("DM_CHROMIUM_PORT", "8765"))
    svc = compose_service()
    app = create_app(svc)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    server = uvicorn.Server(config)
    threading.Thread(target=server.run, daemon=True).start()
    deadline = time.time() + 15
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            print(f"chromium_server_ready port={port}", flush=True)
            break
        except Exception:
            time.sleep(0.2)
    else:
        print("chromium_server_health_timeout", flush=True)
        return 1
    # Parent kills us after dump-dom.
    time.sleep(180)
    return 0


if __name__ == "__main__":
    sys.exit(main())
