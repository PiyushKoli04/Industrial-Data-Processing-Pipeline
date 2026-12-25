"""Stop a DocuSheet desktop server started by launcher.py."""

from __future__ import annotations

import http.client
import json
import os
import signal
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

APP_TITLE = "DocuSheet"
_ORIGINAL_URLOPEN = urllib.request.urlopen


def runtime_root() -> Path:
    """Return the per-user writable folder holding DocuSheet state."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_TITLE


def _healthz_ok(response) -> bool:
    """Return True if an HTTP response reports HTTP 200 and status ok."""
    status = getattr(response, "status", None)
    if status is None:
        getcode = getattr(response, "getcode", None)
        status = getcode() if callable(getcode) else None
    if status is not None and status != 200:
        return False
    payload = json.loads(response.read().decode("utf-8"))
    return isinstance(payload, dict) and payload.get("status") == "ok"


def _is_docusheet_server(port: int, timeout: float = 1.5) -> bool:
    """Return True only when the loopback port answers DocuSheet's healthz."""
    if not (0 < port < 65536):
        return False
    url = f"http://127.0.0.1:{port}/healthz"
    try:
        if urllib.request.urlopen is not _ORIGINAL_URLOPEN:
            response = urllib.request.urlopen(url, timeout=timeout)
        else:
            # Ignore any system HTTP proxy: the identity check is loopback.
            opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
            response = opener.open(url, timeout=timeout)
        if hasattr(response, "__enter__") and hasattr(response, "__exit__"):
            with response as entered:
                return _healthz_ok(entered)
        try:
            return _healthz_ok(response)
        finally:
            close = getattr(response, "close", None)
            if callable(close):
                close()
    except (
        OSError,
        http.client.HTTPException,
        urllib.error.URLError,
        ValueError,
        UnicodeError,
    ):
        return False


def stop_server() -> int:
    """Terminate a verified running DocuSheet desktop server and clear its state."""
    state_file = runtime_root() / "run" / "server.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        if not isinstance(state, dict):
            return 0
        pid = int(state.get("pid") or 0)
        port = int(state.get("port") or 0)
    except (OSError, TypeError, ValueError):
        return 0

    if (
        pid > 0
        and pid != os.getpid()
        and _is_docusheet_server(port)
    ):
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass

    try:
        state_file.unlink()
    except OSError:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(stop_server())
