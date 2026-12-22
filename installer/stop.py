"""Stop a DocuSheet desktop server started by launcher.py."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
from pathlib import Path

APP_TITLE = "DocuSheet"


def runtime_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_TITLE


def stop_server() -> int:
    state_file = runtime_root() / "run" / "server.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
        pid = int(state.get("pid") or 0)
    except (OSError, ValueError):
        return 0

    if pid > 0 and pid != os.getpid():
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
