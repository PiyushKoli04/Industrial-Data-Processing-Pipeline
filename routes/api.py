from __future__ import annotations

import json
import shutil
import subprocess
import time
import uuid
from datetime import date, datetime
from pathlib import Path

from flask import Blueprint, current_app, jsonify, request, send_file

from db import create_job, get_db, get_job, list_jobs
from services.formatting import job_to_dict
from services.ingestion import IngestionError, validate_document_file
from services.ocr import find_tesseract
from services.runner import enqueue_job
from services.storage import (
    InvalidUploadError,
    UnsafePathError,
    safe_job_dir,
    safe_join,
    validate_upload_metadata,
)

bp = Blueprint("api", __name__, url_prefix="/api")

MAX_FILES_PER_UPLOAD = 10


def _json_error(message: str, status: int = 400):
    return jsonify({"error": message}), status


def _tesseract_check() -> dict[str, str]:
    configured = (current_app.config.get("TESSERACT_CMD") or "").strip()
    binary = find_tesseract(configured)
    if binary is None:
        return {
            "key": "tesseract",
            "label": "OCR engine",
            "status": "warning",
            "detail": "Tesseract was not found. Install it before OCR processing.",
        }

    try:
        result = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        first_line = (result.stdout or result.stderr or "").splitlines()[0].strip()
        version = first_line or f"Found at {binary}"

        language_result = subprocess.run(
            [str(binary), "--list-langs"],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        language_text = f"{language_result.stdout}\n{language_result.stderr}".lower()
        language = current_app.config.get("OCR_LANGUAGE", "eng")
        if f"\n{language}\n" not in f"\n{language_text}\n" and language not in language_text.split():
            return {
                "key": "tesseract",
                "label": "OCR engine",
                "status": "warning",
                "detail": f"{version} at {binary}; language data '{language}' is missing.",
            }

        return {
            "key": "tesseract",
            "label": "OCR engine",
            "status": "ok",
            "detail": f"{version} at {binary}",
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


def _job_stage(job: dict) -> str:
    if job["status"] == "queued":
        return "Waiting for the local worker"
    if job["status"] == "processing":
        progress = int(job.get("progress") or 0)
        if progress < 10:
            return "Validating the document"
        if progress < 90:
            return "Reading pages and extracting text"
        return "Saving the extracted result"
    if job["status"] == "review":
        return "Text extraction complete"
    if job["status"] == "failed":
        return "Processing stopped"
    return "Ready"


def _result_json(job: dict):
    result_path = job.get("result_path")
    if not result_path:
        return None
    try:
        path = safe_join(Path(current_app.config["DATA_DIR"]), result_path)
    except UnsafePathError:
        return None
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _discard_upload(upload_dir: Path | None) -> None:
    """Remove a rejected upload after the exception traceback has been released.

    PyMuPDF memory-maps PDFs while inspecting them. On Windows the map can keep
    the file locked until the caught exception goes out of scope, so cleanup is
    deliberately performed outside the ``except`` block with a short retry.
    """
    if upload_dir is None:
        return
    for attempt in range(3):
        try:
            shutil.rmtree(upload_dir)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 2:
                shutil.rmtree(upload_dir, ignore_errors=True)
                return
            time.sleep(0.1)


@bp.post("/documents")
def upload_documents():
    files = request.files.getlist("files")
    if not files:
        return _json_error("No files were uploaded.", 400)
    if len(files) > MAX_FILES_PER_UPLOAD:
        return _json_error(
            f"Upload up to {MAX_FILES_PER_UPLOAD} files at a time.", 400
        )

    paths = current_app.config["PATHS"]
    max_bytes = int(current_app.config["MAX_UPLOAD_MB"]) * 1024 * 1024
    max_pages = int(current_app.config["MAX_PAGES"])
    app = current_app._get_current_object()

    created: list[dict] = []
    errors: list[dict[str, str]] = []

    for storage in files:
        original_name = storage.filename or "document"
        job_id = uuid.uuid4().hex
        upload_dir = None
        error_message = None
        try:
            try:
                storage.stream.seek(0, 2)
                declared_size = int(storage.stream.tell())
                storage.stream.seek(0)
            except (AttributeError, OSError):
                declared_size = 0

            safe_name, extension = validate_upload_metadata(
                original_name, declared_size, max_bytes
            )
            upload_dir = safe_job_dir(paths["uploads"], job_id)
            upload_dir.mkdir(parents=True, exist_ok=True)
            target = safe_join(upload_dir, safe_name)
            storage.save(target)

            actual_size = target.stat().st_size
            if actual_size != declared_size:
                validate_upload_metadata(original_name, actual_size, max_bytes)

            validate_document_file(
                target,
                extension,
                max_bytes=max_bytes,
                max_pages=max_pages,
            )
            job = create_job(job_id, safe_name, extension)
            enqueue_job(app, job_id)
            current_job = get_job(job_id) or job
            created.append(job_to_dict(current_job))
        except (InvalidUploadError, UnsafePathError, IngestionError) as exc:
            error_message = str(exc)
        except Exception:  # pragma: no cover - defensive
            error_message = "This file could not be queued. Try again."

        if error_message is not None:
            _discard_upload(upload_dir)
            errors.append({"file": original_name, "error": error_message})

    payload = {
        "jobs": created,
        "count": len(created),
        "errors": errors,
    }
    if not created:
        return jsonify(payload), 400
    return jsonify(payload), 201


@bp.get("/jobs/<job_id>")
def job_status(job_id: str):
    job = get_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)

    payload = job_to_dict(job)
    payload.update(
        {
            "stage": _job_stage(job),
            "result_ready": _result_json(job) is not None,
            "result_url": f"/api/jobs/{job_id}/result",
            "pages_url": f"/api/jobs/{job_id}/pages",
        }
    )
    return jsonify(payload)


@bp.get("/jobs/<job_id>/result")
def job_result(job_id: str):
    job = get_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)

    result = _result_json(job)
    if result is None:
        if job["status"] == "failed":
            return _json_error(job.get("error") or "This job has no result.", 409)
        return _json_error("The result is not ready yet.", 409)
    return jsonify(result)


@bp.get("/jobs/<job_id>/pages/<int:page_number>")
def job_page(job_id: str, page_number: int):
    job = get_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    if page_number < 1 or (job["pages"] and page_number > int(job["pages"])):
        return _json_error("Page not found.", 404)

    thumb = request.args.get("thumb") == "1"
    suffix = "-thumb" if thumb else ""
    try:
        pages_dir = safe_job_dir(current_app.config["PATHS"]["pages"], job_id)
        path = safe_join(pages_dir, f"page-{page_number:03d}{suffix}.png")
    except UnsafePathError:
        return _json_error("Page not found.", 404)
    if not path.is_file():
        return _json_error("Page not found.", 404)

    response = send_file(
        path,
        mimetype="image/png",
        conditional=True,
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response

