from __future__ import annotations

import shutil
import subprocess
from datetime import date, datetime
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request

from db import get_db, list_jobs
from services.formatting import job_to_dict

bp = Blueprint("api", __name__, url_prefix="/api")


def _json_error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def _tesseract_check() -> dict[str, str]:
    configured = (current_app.config.get("TESSERACT_CMD") or "").strip()
    candidates: list[str] = []
    if configured:
        candidates.append(configured)

    found = shutil.which("tesseract")
    if found:
        candidates.append(found)

    common = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    if common.exists():
        candidates.append(str(common))

    binary = next((path for path in candidates if Path(path).exists()), None)
    if not binary:
        return {
            "key": "tesseract",
            "label": "OCR engine",
            "status": "warning",
            "detail": "Tesseract was not found. Install it before Phase 1 OCR.",
        }

    try:
        result = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        first_line = (result.stdout or result.stderr or "").splitlines()[0].strip()
        detail = first_line or f"Found at {binary}"
        return {
            "key": "tesseract",
            "label": "OCR engine",
            "status": "ok",
            "detail": f"{detail} ({binary})",
        }
    except (OSError, subprocess.SubprocessError) as exc:
        return {
            "key": "tesseract",
            "label": "OCR engine",
            "status": "error",
            "detail": f"Tesseract exists but could not run: {exc}",
        }


def health_snapshot() -> dict[str, object]:
    checks: list[dict[str, str]] = []

    try:
        get_db().execute("SELECT 1").fetchone()
        checks.append(
            {
                "key": "database",
                "label": "Database",
                "status": "ok",
                "detail": "SQLite is ready.",
            }
        )
    except Exception as exc:  # pragma: no cover - defensive
        checks.append(
            {
                "key": "database",
                "label": "Database",
                "status": "error",
                "detail": f"Database check failed: {exc}",
            }
        )

    data_dir = Path(current_app.config["DATA_DIR"])
    try:
        probe = data_dir / ".write-check"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        checks.append(
            {
                "key": "storage",
                "label": "Storage",
                "status": "ok",
                "detail": f"Writable data folder: {data_dir}",
            }
        )
    except OSError as exc:
        checks.append(
            {
                "key": "storage",
                "label": "Storage",
                "status": "error",
                "detail": f"Data folder is not writable: {exc}",
            }
        )

    font_path = Path(current_app.static_folder or "") / "fonts" / "Outfit-Variable.ttf"
    checks.append(
        {
            "key": "font",
            "label": "Bundled font",
            "status": "ok" if font_path.exists() else "error",
            "detail": "Outfit font is available offline." if font_path.exists() else "Bundled font is missing.",
        }
    )

    checks.append(_tesseract_check())

    required = {"database", "storage", "font"}
    required_ok = all(
        check["status"] == "ok" for check in checks if check["key"] in required
    )
    optional_ok = all(
        check["status"] == "ok" for check in checks if check["key"] not in required
    )
    overall = "ok" if required_ok and optional_ok else ("attention" if required_ok else "error")

    return {
        "status": overall,
        "version": current_app.config["APP_VERSION"],
        "mode": "offline",
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "checks": checks,
    }


@bp.get("/jobs")
def jobs():
    date_param = (request.args.get("date") or "").strip()
    search = (request.args.get("search") or "").strip()

    if date_param:
        try:
            date.fromisoformat(date_param)
        except ValueError:
            return _json_error("Invalid date. Use YYYY-MM-DD.")
    if len(search) > 100:
        return _json_error("Search text must be 100 characters or fewer.")

    rows = list_jobs(date_str=date_param or None, search=search or None, limit=50)
    payload = [job_to_dict(row) for row in rows]
    return jsonify(
        {
            "jobs": payload,
            "count": len(payload),
            "filters": {"date": date_param or None, "search": search or None},
        }
    )


@bp.get("/health")
def health():
    return jsonify(health_snapshot())
