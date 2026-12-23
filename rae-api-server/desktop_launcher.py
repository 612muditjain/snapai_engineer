"""Standalone Windows Desktop Launcher for Reverse API Engineer."""

from __future__ import annotations

import os
import socket
import subprocess
import threading
import time
import webbrowser
from pathlib import Path

import uvicorn

from app import app

HOST = "127.0.0.1"
PORT = 8787
URL = f"http://{HOST}:{PORT}/"


def _is_port_open(host: str, port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((host, port)) == 0


def _open_app_window(url: str) -> None:
    """Open the UI in Edge/Chrome app mode so it behaves like a desktop software window."""
    browser_candidates = [
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    ]
    for exe in browser_candidates:
        if Path(exe).exists():
            try:
                subprocess.Popen([exe, f"--app={url}"])
                return
            except OSError:
                pass
    webbrowser.open(url)


def main() -> None:
    if _is_port_open(HOST, PORT):
        print(f"SnapAPI is already running at {URL}")
        _open_app_window(URL)
        return

    server_thread = threading.Thread(
        target=uvicorn.run,
        args=(app,),
        kwargs={"host": HOST, "port": PORT, "log_level": "warning"},
        daemon=True,
    )
    server_thread.start()

    # Wait briefly for uvicorn to bind
    for _ in range(40):
        if _is_port_open(HOST, PORT):
            break
        time.sleep(0.2)

    print("============================================================")
    print("  SnapAPI — Desktop App & Live JSON API Server")
    print(f"  App & Landing Page : {URL}")
    print(f"  Admin Dashboard    : {URL}admin")
    print(f"  API Docs           : {URL}docs")
    print("  Keep this window open while using the app or Postman.")
    print("  Press Ctrl+C or close this window to stop the server.")
    print("============================================================")

    _open_app_window(URL)

    try:
        while server_thread.is_alive():
            time.sleep(1)
    except KeyboardInterrupt:
        print("\nShutting down SnapAPI...")


if __name__ == "__main__":
    main()
