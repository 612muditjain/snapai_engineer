"""Manage an optional Cloudflare Quick Tunnel for public HTTPS Live URLs."""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path

TRYCLOUDFLARE_RE = re.compile(r"https://[a-zA-Z0-9-]+\.trycloudflare\.com")


class TunnelManager:
    def __init__(self, bin_dir: Path) -> None:
        self.bin_dir = bin_dir
        self._proc: subprocess.Popen[str] | None = None
        self._public_url: str | None = None
        self._lock = threading.Lock()
        self._status = "stopped"
        self._error: str | None = None

    def _find_binary(self) -> str | None:
        local_exe = self.bin_dir / "cloudflared.exe"
        if local_exe.exists():
            return str(local_exe)
        return shutil.which("cloudflared")

    def start(self, port: int = 8787, tunnel_token: str | None = None) -> dict[str, str | None]:
        with self._lock:
            if self._proc and self._proc.poll() is None:
                return self.status()

            binary = self._find_binary()
            if not binary:
                self._status = "unavailable"
                self._error = "cloudflared.exe not found"
                return self.status()

            self._public_url = None
            self._error = None
            self._status = "starting"

            creationflags = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
            cmd = (
                [binary, "tunnel", "--no-autoupdate", "run", "--token", tunnel_token.strip()]
                if tunnel_token and tunnel_token.strip()
                else [binary, "tunnel", "--url", f"http://127.0.0.1:{port}", "--no-autoupdate"]
            )
            try:
                self._proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                )
            except OSError as exc:
                self._status = "error"
                self._error = str(exc)
                return self.status()

            if tunnel_token and tunnel_token.strip():
                self._status = "running-named"
            threading.Thread(target=self._read_output, daemon=True).start()
            return self.status()

    def _read_output(self) -> None:
        proc = self._proc
        if not proc or not proc.stdout:
            return
        for line in proc.stdout:
            match = TRYCLOUDFLARE_RE.search(line)
            if match:
                with self._lock:
                    self._public_url = match.group(0)
                    self._status = "running"
        with self._lock:
            if proc.poll() is not None and self._status != "stopped":
                self._status = "stopped"

    def stop(self) -> dict[str, str | None]:
        with self._lock:
            self._status = "stopped"
            self._public_url = None
            if self._proc and self._proc.poll() is None:
                self._proc.terminate()
                try:
                    self._proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    self._proc.kill()
            self._proc = None
            return self.status()

    def get_public_url(self) -> str | None:
        with self._lock:
            if self._proc and self._proc.poll() is not None:
                self._public_url = None
                self._status = "stopped"
            return self._public_url

    def status(self) -> dict[str, str | None]:
        return {
            "status": self._status,
            "public_url": self._public_url,
            "error": self._error,
        }
