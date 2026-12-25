"""Desktop launcher for the installed offline DocuSheet build.

The installer bundles an embeddable Python runtime, the app, Tesseract and the
OCRia-nano model. This script starts the local Waitress server on loopback,
opens the user's browser, and keeps all data under
``%LOCALAPPDATA%\\DocuSheet``. No network connection is required.
"""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path

APP_ROOT = Path(__file__).resolve().parent
APP_TITLE = "DocuSheet"
HOST = "127.0.0.1"
DEFAULT_PORT = 8765


def runtime_root() -> Path:
    """Return the per-user writable folder used for data, logs and state."""
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / APP_TITLE


def load_env_file(path: Path) -> None:
    """Load KEY=VALUE pairs without overriding the real environment."""
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def configure_environment() -> dict[str, Path]:
    """Set offline defaults before the Flask app imports its settings."""
    runtime = runtime_root()
    data_dir = runtime / "data"
    log_dir = runtime / "logs"
    run_dir = runtime / "run"
    for path in (runtime, data_dir, log_dir, run_dir):
        path.mkdir(parents=True, exist_ok=True)

    load_env_file(runtime / "config.env")

    os.environ.setdefault("DATA_DIR", str(data_dir))
    os.environ.setdefault("APP_MODE", "offline")
    os.environ.setdefault("SCHEMA_SUGGESTER", "rules")
    os.environ.setdefault("HOSTED_LLM_ENABLED", "false")
    os.environ.setdefault("ML_ENABLED", "false")
    os.environ.setdefault("OCR_BACKEND", "auto")
    os.environ.setdefault("PYTHONUTF8", "1")
    # Never write __pycache__ into the install directory: it keeps upgrades and
    # uninstalls clean and works even when the app folder is read-only.
    os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")
    sys.dont_write_bytecode = True

    # Make accidental outbound calls fail fast instead of waiting on the network.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("DO_NOT_TRACK", "1")

    tesseract = APP_ROOT / "tesseract" / "tesseract.exe"
    if tesseract.is_file():
        os.environ.setdefault("TESSERACT_CMD", str(tesseract))
        os.environ.setdefault("TESSDATA_PREFIX", str(tesseract.parent / "tessdata"))

    model_dir = APP_ROOT / "models"
    if model_dir.is_dir():
        os.environ.setdefault("LITEPARSE_MODEL_DIR", str(model_dir))

    Path(os.environ["DATA_DIR"]).mkdir(parents=True, exist_ok=True)
    return {"runtime": runtime, "data": data_dir, "logs": log_dir, "run": run_dir}


def free_port(preferred: int = DEFAULT_PORT) -> int:
    """Prefer a stable port, falling back to any free loopback port."""
    for port in (preferred, 0):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.bind((HOST, port))
                return int(sock.getsockname()[1])
        except OSError:
            continue
    raise RuntimeError("No free local port is available.")


def is_healthy(port: int, timeout: float = 1.5) -> bool:
    """Return True if the loopback server responds with ok on /healthz."""
    url = f"http://{HOST}:{port}/healthz"
    # Ignore any system HTTP proxy: the health check is always loopback.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=timeout) as response:
            if response.status != 200:
                return False
            payload = json.loads(response.read().decode("utf-8"))
            return payload.get("status") == "ok"
    except (OSError, urllib.error.URLError, ValueError):
        return False


def read_state(state_file: Path) -> dict[str, object]:
    """Read the saved server state JSON file, returning {} on failure."""
    try:
        payload = json.loads(state_file.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}
    except (OSError, ValueError):
        return {}


def write_state(state_file: Path, port: int) -> None:
    """Atomically write the running server PID, port, URL, and start time."""
    payload = {
        "pid": os.getpid(),
        "port": port,
        "url": f"http://{HOST}:{port}/",
        "started_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    temporary = state_file.with_suffix(".tmp")
    temporary.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    temporary.replace(state_file)


def remove_state_if_ours(state_file: Path) -> None:
    """Delete the state file only if it belongs to the current process."""
    state = read_state(state_file)
    try:
        pid = int(state.get("pid") or 0)
    except (TypeError, ValueError):
        return
    if pid == os.getpid():
        try:
            state_file.unlink()
        except OSError:
            pass


def open_browser(url: str) -> None:
    """Open the given URL in the default browser unless disabled by env."""
    if os.environ.get("DOCUSHEET_NO_BROWSER") == "1":
        return
    try:
        if webbrowser.open(url):
            return
    except Exception:
        pass
    try:
        os.startfile(url)  # type: ignore[attr-defined]
    except Exception:
        pass


def _open_when_ready(port: int) -> None:
    """Poll the local server until healthy, then open it in the browser."""
    deadline = time.time() + 45
    while time.time() < deadline:
        if is_healthy(port, timeout=1.0):
            open_browser(f"http://{HOST}:{port}/")
            return
        time.sleep(0.25)


def _show_error(message: str) -> None:
    """Display a Windows error dialog when startup fails."""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.user32.MessageBoxW(None, message, APP_TITLE, 0x10)
        except Exception:
            pass


def _redirect_std_streams(log_dir: Path) -> None:
    """Redirect missing stdout/stderr streams to launcher.log for GUI launches."""
    if sys.stdout is not None and sys.stderr is not None:
        return
    log_path = log_dir / "launcher.log"
    try:
        stream = open(log_path, "a", encoding="utf-8", buffering=1)
    except OSError:
        return
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main() -> int:
    """Start the offline desktop server or reuse an already healthy instance."""
    try:
        paths = configure_environment()
    except Exception as exc:  # pragma: no cover - desktop error path
        _show_error(f"DocuSheet could not start.\n\n{exc}")
        return 1
    state_file = paths["run"] / "server.json"
    _redirect_std_streams(paths["logs"])

    existing = read_state(state_file)
    try:
        existing_port = int(existing.get("port") or 0)
    except (TypeError, ValueError):
        existing_port = 0
    if existing_port and is_healthy(existing_port):
        open_browser(f"http://{HOST}:{existing_port}/")
        return 0

    try:
        port = free_port(DEFAULT_PORT)
        write_state(state_file, port)

        from app import create_app
        from services.cleanup import start_cleanup_worker, sweep_expired
        from services.runner import recover_jobs
        from waitress import serve

        app = create_app()
        sweep_expired(app)
        start_cleanup_worker(app)
        recover_jobs(app)

        threading.Thread(
            target=_open_when_ready,
            args=(port,),
            name="docu-sheet-browser",
            daemon=True,
        ).start()

        serve(
            app,
            host=HOST,
            port=port,
            threads=4,
            channel_timeout=300,
        )
        return 0
    except Exception as exc:  # pragma: no cover - desktop error path
        details = traceback.format_exc()
        try:
            with open(paths["logs"] / "launcher.log", "a", encoding="utf-8") as log:
                log.write(f"\n[{datetime.now().isoformat()}] startup failed\n{details}\n")
        except OSError:
            pass
        _show_error(
            "DocuSheet could not start.\n\n"
            f"{exc}\n\nSee the log file:\n{paths['logs'] / 'launcher.log'}"
        )
        return 1
    finally:
        remove_state_if_ours(state_file)


if __name__ == "__main__":
    raise SystemExit(main())
