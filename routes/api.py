from __future__ import annotations

import json
import math
import re
import shutil
import subprocess
import time
import uuid
import zipfile
from datetime import date, datetime
from io import BytesIO
from pathlib import Path

from flask import Blueprint, current_app, g, jsonify, request, send_file
from pydantic import ValidationError
from werkzeug.utils import secure_filename

from adapters import AdapterError, RemoteAdapter
from db import (
    count_jobs,
    create_job,
    delete_user_job_row,
    get_db,
    get_job,
    get_setting,
    list_jobs,
    set_setting,
    update_job,
    update_job_record,
)
from schemas import DocumentResult, OutputSchema
from services.excel_generator import export_workbook
from services.formatting import job_to_dict
from services.imputation import (
    ImputationError,
    apply_fills,
    detect_missing_numeric_values,
    load_imputations,
    merge_imputations,
    prune_stale_imputations,
    write_imputations,
)
from services.ingestion import IngestionError, validate_document_file
from services.ml_analysis import load_analysis, write_analysis
from services.ml_client import MLAnalysisClientError, analyze_result
from services.ocr import find_tesseract, ocria_model_status
from services.processing_mode import (
    current_processing_mode,
    remote_configuration,
    save_processing_mode,
)
from services.results import load_result, write_result
from services.retention import expires_at
from services.runner import cancel_or_wait_jobs, enqueue_job
from services.schema_suggester import (
    SuggestionInvalid,
    mark_suggestion_approved,
    validate_suggested_schema,
)
from services.storage import (
    InvalidUploadError,
    UnsafePathError,
    generated_upload_name,
    safe_job_dir,
    safe_join,
    validate_upload_metadata,
)
from services.suggestion_store import load_suggestion, write_suggestion
from services.template_matching import rank_templates
from services.templates_store import (
    TemplateError,
    delete_schema_template,
    get_saved_template,
    list_saved_templates,
    save_schema_template,
)
from services.validation import CoercionError, normalise_field_value, validate_result
from services.verified_records import (
    VerifiedRecordDuplicate,
    VerifiedRecordError,
    create_verified_record,
    delete_verified_record,
    list_verified_records,
)

bp = Blueprint("api", __name__, url_prefix="/api")

MAX_FILES_PER_UPLOAD = 10
_EXCEL_SHEET_FORBIDDEN = re.compile(r"[:\\/?*\[\]]")

# Only Boolean global settings may be saved through /api/settings. Global
# settings are admin-only; per-user preferences live on the profile page.
_ALLOWED_SETTINGS_KEYS = {"auto_approve"}


def _uid() -> int | None:
    """Return the signed-in user's integer ID, or None without user auth."""
    user = getattr(g, "user", None)
    if user is None:
        return None
    return int(user["id"])


def _owned_job(job_id: str) -> dict | None:
    """Return a job only when it belongs to the signed-in user."""
    return get_job(job_id, user_id=_uid())


def _low_confidence_threshold() -> float:
    """Return the signed-in user's threshold, falling back to the app default."""
    user = getattr(g, "user", None)
    value = user.get("low_confidence_threshold") if user is not None else None
    if value is not None:
        try:
            return float(value)
        except (TypeError, ValueError):
            pass
    return float(current_app.config["LOW_CONFIDENCE_THRESHOLD"])


def _is_admin() -> bool:
    """Return whether global settings are available to this request."""
    user = getattr(g, "user", None)
    if user is None:
        return True
    return bool(user.get("is_admin"))


def _unique_sheet_name(base: str, used: set[str]) -> str:
    """Return a valid, unique Excel sheet title of at most 31 characters."""
    cleaned = _EXCEL_SHEET_FORBIDDEN.sub("", str(base)).strip() or "Sheet"
    candidate = cleaned[:31].strip() or "Sheet"
    if candidate.lower() in used:
        counter = 2
        while True:
            suffix = f" {counter}"
            stem = cleaned[: 31 - len(suffix)].rstrip() or "Sheet"
            candidate = f"{stem}{suffix}"
            if candidate.lower() not in used:
                break
            counter += 1
    used.add(candidate.lower())
    return candidate


def _json_error(message: str, status: int = 400):
    """Return a JSON error response with the given message and HTTP status."""
    return jsonify({"error": message}), status


def _tesseract_check() -> dict[str, str]:
    """Check whether Tesseract is installed and has the configured language data."""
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


def _ocria_check(required: bool = False) -> dict[str, str]:
    """Report availability of the OCRia-nano handwriting model."""
    available, detail = ocria_model_status()
    if available:
        return {
            "key": "ocria-nano",
            "label": "Handwriting OCR",
            "status": "ok",
            "detail": detail,
        }
    return {
        "key": "ocria-nano",
        "label": "Handwriting OCR",
        "status": "error" if required else "warning",
        "detail": detail,
    }


def _suggester_check() -> dict[str, str]:
    """Report configuration status for the selected schema suggester backend."""
    source = str(current_app.config.get("SCHEMA_SUGGESTER") or "rules").lower()
    if source not in {"rules", "local", "hosted"}:
        return {
            "key": "schema_suggestions",
            "label": "Schema suggestions",
            "status": "warning",
            "detail": "Unknown suggester setting; rules will be used.",
        }
    if source == "rules":
        return {
            "key": "schema_suggestions",
            "label": "Schema suggestions",
            "status": "ok",
            "detail": "Rules-based suggestions are ready.",
        }
    if source == "local":
        model = str(current_app.config.get("LOCAL_LLM_MODEL") or "").strip()
        base_url = str(current_app.config.get("LOCAL_LLM_BASE_URL") or "").strip()
        if not model or not base_url:
            return {
                "key": "schema_suggestions",
                "label": "Schema suggestions",
                "status": "warning",
                "detail": "Built-in model is selected but not configured; rules will be used.",
            }
        return {
            "key": "schema_suggestions",
            "label": "Schema suggestions",
            "status": "ok",
            "detail": f"Built-in model configured: {model}",
        }
    if not bool(current_app.config.get("HOSTED_LLM_ENABLED")):
        return {
            "key": "schema_suggestions",
            "label": "Schema suggestions",
            "status": "warning",
            "detail": "Hosted suggestions are disabled; rules will be used.",
        }
    model = str(current_app.config.get("HOSTED_LLM_MODEL") or "").strip()
    if not model:
        return {
            "key": "schema_suggestions",
            "label": "Schema suggestions",
            "status": "warning",
            "detail": "Hosted suggestions are enabled but no model is configured.",
        }
    return {
        "key": "schema_suggestions",
        "label": "Schema suggestions",
        "status": "ok",
        "detail": f"Hosted model configured: {model}",
    }


def _remote_adapter() -> RemoteAdapter:
    """Build a RemoteAdapter from the current Flask configuration."""
    return RemoteAdapter(
        base_url=str(current_app.config.get("REMOTE_SERVICE_URL") or ""),
        token=str(current_app.config.get("REMOTE_SERVICE_TOKEN") or ""),
        timeout=float(current_app.config.get("REMOTE_TIMEOUT", 120)),
        connect_timeout=float(current_app.config.get("REMOTE_CONNECT_TIMEOUT", 5)),
        health_timeout=float(current_app.config.get("REMOTE_HEALTH_TIMEOUT", 5)),
        max_upload_bytes=int(current_app.config["REMOTE_MAX_UPLOAD_MB"])
        * 1024
        * 1024,
        verify=bool(current_app.config.get("REMOTE_VERIFY_TLS", True)),
    )


def _remote_check(mode: str) -> dict[str, str]:
    """Check configuration and live health of the connected remote service."""
    remote = remote_configuration()
    if not remote["configured"]:
        return {
            "key": "remote_service",
            "label": "Connected service",
            "status": "error" if mode == "online" else "warning",
            "detail": str(remote["reason"]),
        }
    if mode == "offline":
        return {
            "key": "remote_service",
            "label": "Connected service",
            "status": "ok",
            "detail": (
                f"Configured at {remote['host']}. Standard mode is active, so "
                "no network calls are made."
            ),
        }

    try:
        health = _remote_adapter().health()
    except AdapterError as exc:
        return {
            "key": "remote_service",
            "label": "Connected service",
            "status": "error",
            "detail": str(exc),
        }

    latency = f" ({health.latency_ms} ms)" if health.latency_ms is not None else ""
    return {
        "key": "remote_service",
        "label": "Connected service",
        "status": "ok" if health.ok else "error",
        "detail": f"{health.detail}{latency}",
    }


def health_snapshot() -> dict[str, object]:
    """Collect database, storage, font, OCR, suggester, and remote health checks."""
    checks: list[dict[str, str]] = []
    mode = current_processing_mode()
    remote = remote_configuration()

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
    except Exception as exc:  # noqa: BLE001 - the health check reports any failure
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
            "detail": "Outfit font is available." if font_path.exists() else "Bundled font is missing.",
        }
    )

    checks.append(_tesseract_check())
    backend = str(current_app.config.get("OCR_BACKEND") or "auto").strip().lower()
    backend = backend.replace("_", "-")
    if backend != "tesseract":
        ocria_available, _ = ocria_model_status()
        if ocria_available or backend != "auto":
            checks.append(_ocria_check(required=backend != "auto"))
    checks.append(_suggester_check())
    if mode == "online" or remote["configured"]:
        checks.append(_remote_check(mode))

    required = {"database", "storage", "font"}
    if mode == "online":
        required.add("remote_service")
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
        "mode": mode,
        "checked_at": datetime.now().isoformat(timespec="seconds"),
        "checks": checks,
    }


@bp.get("/jobs")
def jobs():
    """List jobs filtered by optional date, search text, status, and page."""
    date_param = (request.args.get("date") or "").strip()
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()
    search = (request.args.get("search") or request.args.get("q") or "").strip()

    for value in (date_param, date_from, date_to):
        if not value:
            continue
        try:
            date.fromisoformat(value)
        except ValueError:
            return _json_error("Invalid date. Use YYYY-MM-DD.")
    if date_from and date_to and date_from > date_to:
        return _json_error("Start date must be on or before end date.")
    if len(search) > 100:
        return _json_error("Search text must be 100 characters or fewer.")

    status_param = (request.args.get("status") or "").strip()
    if status_param and status_param not in [
        "queued",
        "processing",
        "review",
        "ready",
        "exported",
        "failed",
        "expired",
    ]:
        return _json_error("Invalid status filter.")

    exported_raw = (request.args.get("exported") or "").strip().lower()
    if exported_raw in {"1", "true", "yes"}:
        exported = True
    elif exported_raw in {"0", "false", "no"}:
        exported = False
    elif not exported_raw:
        exported = None
    else:
        return _json_error("Exported filter must be true or false.")

    try:
        page = max(1, int(request.args.get("page") or 1))
    except (TypeError, ValueError):
        return _json_error("Page must be a positive integer.")
    try:
        per_page = int(request.args.get("per_page") or 50)
    except (TypeError, ValueError):
        return _json_error("per_page must be a positive integer.")
    per_page = max(1, min(per_page, 100))

    filters = {
        "user_id": _uid(),
        "date_str": date_param or None,
        "search": search or None,
        "status": status_param or None,
        "date_from": date_from or None,
        "date_to": date_to or None,
        "exported": exported,
    }
    total = count_jobs(**filters)
    pages = max(1, math.ceil(total / per_page))
    page = min(page, pages)
    rows = list_jobs(
        limit=per_page,
        offset=(page - 1) * per_page,
        **filters,
    )
    user_row = get_db().execute(
        "SELECT retention_days FROM users WHERE id = ?", (_uid(),)
    ).fetchone()
    user_days = user_row["retention_days"] if user_row else None
    base_hours = float(current_app.config.get("RETENTION_HOURS", 24))
    max_days = int(current_app.config.get("MAX_USER_RETENTION_DAYS", 90) or 90)
    payload = []
    for row in rows:
        item = job_to_dict(row)
        item["expires_at"] = expires_at(
            row.get("created_at"), base_hours, user_days, max_days
        )
        payload.append(item)
    return jsonify(
        {
            "jobs": payload,
            "count": len(payload),
            "total": total,
            "page": page,
            "pages": pages,
            "per_page": per_page,
            "filters": {
                "date": date_param or None,
                "search": search or None,
                "status": status_param or None,
                "date_from": date_from or None,
                "date_to": date_to or None,
                "exported": exported,
            },
        }
    )


@bp.get("/health")
def health():
    """Return the JSON health snapshot for the application."""
    return jsonify(health_snapshot())


@bp.get("/remote/health")
def remote_health():
    """Probe the configured remote processing service and return its health."""
    remote = remote_configuration()
    if not remote["configured"]:
        return _json_error(str(remote["reason"]), 400)
    try:
        adapter = _remote_adapter()
        status = adapter.health()
    except AdapterError as exc:
        return jsonify(
            {
                "ok": False,
                "detail": str(exc),
                "host": remote["host"],
                "version": None,
                "latency_ms": None,
            }
        )
    return jsonify(
        {
            "ok": status.ok,
            "detail": status.detail,
            "host": remote["host"],
            "version": status.version,
            "latency_ms": status.latency_ms,
            "retention_hours": remote["retention_hours"],
        }
    )


@bp.post("/settings/mode")
def update_processing_mode():
    """Switch the persisted processing mode between offline and online."""
    if not _is_admin():
        return _json_error("Admin access is required for global settings.", 403)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("Send a JSON object containing a mode.")
    mode = str(payload.get("mode") or "").strip().lower()
    if mode not in {"offline", "online"}:
        return _json_error("Processing mode must be Standard or Connected.")
    if mode == "online":
        remote = remote_configuration()
        if not remote["configured"]:
            return _json_error(
                f"{remote['reason']} Configure the connected service before "
                "switching modes.",
                400,
            )
    try:
        save_processing_mode(mode)
    except ValueError as exc:
        return _json_error(str(exc))
    return jsonify(
        {
            "mode": mode,
            "processing_mode": mode,
            "remote": remote_configuration(),
        }
    )


def _job_stage(job: dict) -> str:
    """Return a human-readable processing stage description for a job."""
    mode = str(job.get("processing_mode") or "offline")
    if job["status"] == "queued":
        return "Waiting for the worker"
    if job["status"] == "processing":
        progress = int(job.get("progress") or 0)
        if mode == "online":
            if progress < 20:
                return "Preparing the upload"
            if progress < 90:
                return "Waiting for the connected service"
            return "Saving the result"
        if progress < 10:
            return "Validating the document"
        if progress < 90:
            return "Reading pages and extracting text"
        return "Saving the extracted result"
    if job["status"] == "review":
        return "Text extraction complete"
    if job["status"] == "failed":
        if job.get("fallback_available"):
            return "Waiting for your fallback decision"
        return "Processing stopped"
    return "Ready"


def _result_json(job: dict):
    """Load the raw JSON result dict for a job, or None if unavailable."""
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


def _load_document(job: dict) -> DocumentResult | None:
    """Load and validate the DocumentResult model for a job."""
    return load_result(current_app.config["DATA_DIR"], job)


def _available_sources(result: DocumentResult) -> tuple[list[dict], list[dict]]:
    """Summarize extracted fields and tables available for schema mapping."""
    fields: dict[str, dict] = {}
    for page in result.pages:
        for field_value in page.fields:
            item = fields.setdefault(
                field_value.key,
                {
                    "key": field_value.key,
                    "label": field_value.label,
                    "type": field_value.data_type,
                    "pages": [],
                },
            )
            if page.page_number not in item["pages"]:
                item["pages"].append(page.page_number)

    tables = []
    for page in result.pages:
        for table in page.tables:
            tables.append(
                {
                    "table_id": table.table_id,
                    "page": page.page_number,
                    "headers": list(table.headers),
                    "rows": len(table.rows),
                }
            )
    return list(fields.values()), tables


def _suggestion_payload(result: DocumentResult) -> dict | None:
    """Load and validate the saved schema suggestion sidecar for a document."""
    record = load_suggestion(current_app.config["DATA_DIR"], result.job_id)
    if record is None:
        return None
    if record.suggested_schema is not None:
        try:
            validate_suggested_schema(record.suggested_schema, result)
        except SuggestionInvalid:
            record = record.model_copy(
                update={
                    "suggested_schema": None,
                    "fallback_reason": (
                        "The saved suggestion no longer matches this document."
                    ),
                }
            )
    return record.model_dump(mode="json", by_alias=True)


def _current_imputations(result: DocumentResult) -> list[dict]:
    """Load imputation records for a job and prune any that are stale."""
    data_dir = current_app.config["DATA_DIR"]
    records = load_imputations(data_dir, result.job_id)
    pruned = prune_stale_imputations(result, records)
    if len(pruned) != len(records):
        write_imputations(data_dir, result.job_id, pruned)
    return pruned


def _imputation_payload(result: DocumentResult) -> dict:
    """Build the missing numeric values and applied imputations payload."""
    return {
        "missing_values": detect_missing_numeric_values(result),
        "imputations": _current_imputations(result),
    }


def _validation_payload(
    result: DocumentResult,
    schema: OutputSchema | None,
    version: int | None = None,
) -> dict:
    """Build the combined schema, records, issues, and imputation review payload."""
    available_fields, available_tables = _available_sources(result)
    suggestion = _suggestion_payload(result)
    if schema is not None:
        schema_status = "approved"
    elif suggestion is not None and suggestion.get("schema") is not None:
        schema_status = "suggested"
    else:
        schema_status = "none"
    payload = {
        "job_id": result.job_id,
        "file_name": result.file_name,
        "version": version if version is not None else 1,
        "schema": schema.model_dump(mode="json") if schema is not None else None,
        "schema_status": schema_status,
        "suggestion": suggestion,
        "suggested_preview": None,
        "available_fields": available_fields,
        "available_tables": available_tables,
        "records": [],
        "issues": [],
        "summary": {
            "records": 0,
            "errors": 0,
            "warnings": 0,
            "review_required": bool(available_fields or available_tables),
        },
        **_imputation_payload(result),
    }
    if schema is None:
        if suggestion is not None and suggestion.get("schema"):
            try:
                suggested_schema = OutputSchema.model_validate(suggestion["schema"])
            except ValidationError:
                suggested_schema = None
            if suggested_schema is not None:
                preview = validate_result(
                    result,
                    suggested_schema,
                    low_confidence_threshold=float(
                        _low_confidence_threshold()
                    ),
                )
                payload["suggested_preview"] = {
                    "records": preview.records,
                    "issues": preview.issues,
                    "summary": preview.summary(),
                }
        return payload

    report = validate_result(
        result,
        schema,
        low_confidence_threshold=float(
            _low_confidence_threshold()
        ),
    )
    payload.update(
        {
            "records": report.records,
            "issues": report.issues,
            "summary": report.summary(),
        }
    )
    return payload


def _error_json(message: str, status: int = 400, details: str | None = None):
    """Return a JSON error response with optional validation details."""
    body = {"error": message}
    if details:
        body["details"] = details
    return jsonify(body), status


@bp.put("/jobs/<job_id>/records")
def update_records(job_id: str):
    """Apply manual field and table cell edits to a job with version checking."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    if job["status"] in {"queued", "processing"}:
        return _json_error("This job is still processing.", 409)

    result = _load_document(job)
    if result is None:
        return _json_error("The extracted result is not available.", 409)

    current_version = job.get("version", 1)

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("Send a JSON object with field or table edits.", 400)

    new_version = current_version + 1
    if "version" in payload:
        client_version = payload.get("version")
        if isinstance(client_version, bool) or not isinstance(client_version, int):
            return _json_error("Version must be an integer.", 400)
        if client_version != current_version:
            return _json_error(
                "Version conflict: the record was modified elsewhere. Refresh to get the latest state.",
                409,
            )

    field_edits = payload.get("fields") or []
    cell_edits = payload.get("cells") or []
    if not isinstance(field_edits, list) or not isinstance(cell_edits, list):
        return _json_error("Field and cell edits must be lists.", 400)

    pages = {page.page_number: page for page in result.pages}
    tables = {
        (page.page_number, table.table_id): table
        for page in result.pages
        for table in page.tables
    }

    try:
        for edit in field_edits:
            if not isinstance(edit, dict):
                raise TypeError("Invalid field edit.")
            page_number = int(edit.get("page") or 0)
            key = str(edit.get("key") or "")
            page = pages.get(page_number)
            field_value = (
                next((item for item in page.fields if item.key == key), None)
                if page is not None
                else None
            )
            if field_value is None:
                raise ValueError(f"Field '{key}' was not found on page {page_number}.")
            raw = edit.get("value")
            if raw is None or str(raw).strip() == "":
                new_value = None
            else:
                try:
                    new_value = normalise_field_value(raw, field_value.data_type)
                except CoercionError:
                    new_value = str(raw).strip()
            if new_value != field_value.value:
                field_value.value = new_value
                if "manually_edited" not in field_value.flags:
                    field_value.flags.append("manually_edited")
                if "imputed" in field_value.flags:
                    field_value.flags.remove("imputed")

        for edit in cell_edits:
            if not isinstance(edit, dict):
                raise TypeError("Invalid table cell edit.")
            page_number = int(edit.get("page") or 0)
            table_id = str(edit.get("table_id") or "")
            table = tables.get((page_number, table_id))
            if table is None:
                raise ValueError(f"Table '{table_id}' was not found on page {page_number}.")
            row_index = int(edit.get("row") if edit.get("row") is not None else -1)
            column_index = int(edit.get("column") if edit.get("column") is not None else -1)
            if not (0 <= row_index < len(table.rows)):
                raise ValueError("Table row is outside the extracted table.")
            row = table.rows[row_index]
            if not (0 <= column_index < len(row.cells)):
                raise ValueError("Table column is outside the extracted table.")
            row.cells[column_index].text = str(edit.get("text") or "").strip()
    except (TypeError, ValueError) as exc:
        return _json_error(str(exc))

    write_result(current_app.config["DATA_DIR"], job, result)
    data_dir = current_app.config["DATA_DIR"]
    pruned = prune_stale_imputations(result, load_imputations(data_dir, job_id))
    write_imputations(data_dir, job_id, pruned)
    update_job(job_id, user_id=_uid(), version=new_version)
    if job["status"] in {"review", "exported"}:
        update_job(job_id, user_id=_uid(), status="review")
    return jsonify(_validation_payload(result, result.proposed_schema, new_version))


@bp.get("/jobs/<job_id>/imputation")
def get_job_imputation(job_id: str):
    """Return missing numeric values and applied imputations for a job."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    result = _load_document(job)
    if result is None:
        return _json_error("The extracted result is not available.", 409)
    return jsonify({"job_id": job_id, **_imputation_payload(result)})


@bp.post("/jobs/<job_id>/imputation")
def apply_job_imputation(job_id: str):
    """Apply user-supplied fills for missing numeric values in a job."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    if job["status"] in {"queued", "processing"}:
        return _json_error("This job is still processing.", 409)

    result = _load_document(job)
    if result is None:
        return _json_error("The extracted result is not available.", 409)

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("Send a JSON object with fills for missing values.")
    fills = payload.get("fills")
    if not isinstance(fills, list) or not fills:
        return _json_error("Provide at least one fill for a missing numeric value.")

    try:
        applied = apply_fills(result, fills)
    except ImputationError as exc:
        return _json_error(str(exc))
    if not applied:
        return _json_error("No missing values were filled.")

    data_dir = current_app.config["DATA_DIR"]
    write_result(data_dir, job, result)
    merged = merge_imputations(load_imputations(data_dir, job_id), applied)
    write_imputations(
        data_dir, job_id, prune_stale_imputations(result, merged)
    )
    if job["status"] in {"review", "exported"}:
        update_job(job_id, user_id=_uid(), status="review")

    response_payload = _validation_payload(result, result.proposed_schema)
    response_payload["applied"] = applied
    return jsonify(response_payload)


@bp.get("/jobs/<job_id>/validate")
def validate_job(job_id: str):
    """Validate a job's extracted result against its current schema."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    result = _load_document(job)
    if result is None:
        return _json_error("The extracted result is not available.", 409)
    return jsonify(_validation_payload(result, result.proposed_schema, job.get("version", 1)))


@bp.get("/settings")
def get_settings():
    """Return persisted UI settings as JSON."""
    if not _is_admin():
        return _json_error("Admin access is required for global settings.", 403)
    return jsonify({
        "auto_approve": get_setting(get_db(), "auto_approve", "0"),
    })


@bp.put("/settings")
def update_settings():
    """Persist a boolean application setting."""
    if not _is_admin():
        return _json_error("Admin access is required for global settings.", 403)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = {}
    key = payload.get("key")
    value = payload.get("value")
    if not isinstance(key, str) or key not in _ALLOWED_SETTINGS_KEYS:
        return _json_error("Unknown setting key.")
    if not isinstance(value, bool):
        return _json_error("Send {key: string, value: boolean}.")
    set_setting(get_db(), key, "1" if value else "0")
    get_db().commit()
    return jsonify({"key": key, "value": value})


@bp.post("/jobs/<job_id>/schema")
def save_job_schema(job_id: str):
    """Validate and save an approved output schema for a job."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    result = _load_document(job)
    if result is None:
        return _json_error("The extracted result is not available.", 409)

    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("Send a JSON object containing a schema.")
    raw_schema = payload.get("schema", payload)
    try:
        schema = OutputSchema.model_validate(raw_schema)
    except ValidationError as exc:
        return _error_json("The output schema is invalid.", 400, str(exc))

    result.proposed_schema = schema
    write_result(current_app.config["DATA_DIR"], job, result)
    record = load_suggestion(current_app.config["DATA_DIR"], job_id)
    approved_record = mark_suggestion_approved(record, schema)
    if approved_record is not None:
        write_suggestion(current_app.config["DATA_DIR"], job_id, approved_record)
    if job["status"] == "exported":
        update_job(job_id, user_id=_uid(), status="review")
    return jsonify(_validation_payload(result, schema))


@bp.get("/jobs/<job_id>/export.xlsx")
def export_job(job_id: str):
    """Generate and download the Excel workbook for an approved job."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    result = _load_document(job)
    if result is None:
        return _json_error("The extracted result is not available.", 409)
    schema = result.proposed_schema
    if schema is None:
        return _json_error("Approve an output schema before exporting.", 409)

    report = validate_result(
        result,
        schema,
        low_confidence_threshold=float(
            _low_confidence_threshold()
        ),
    )
    report_payload = {
        "records": report.records,
        "issues": report.issues,
        "summary": report.summary(),
        "imputations": _current_imputations(result),
    }
    export_path = Path(current_app.config["PATHS"]["exports"]) / f"{job_id}.xlsx"
    try:
        export_workbook(
            export_path,
            result,
            schema,
            report_payload,
            low_confidence_threshold=float(
                _low_confidence_threshold()
            ),
        )
    except OSError:
        return _json_error("The workbook could not be written.", 500)

    update_job(job_id, user_id=_uid(), status="exported")
    base_name = secure_filename(Path(job["file_name"]).stem) or "docu-sheet"
    response = send_file(
        export_path,
        as_attachment=True,
        download_name=f"{base_name}.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        conditional=True,
        max_age=0,
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.get("/templates")
def templates_list():
    """List all saved schema templates."""
    templates = list_saved_templates(user_id=_uid())
    return jsonify({"templates": templates, "count": len(templates)})


@bp.get("/jobs/<job_id>/templates/match")
def job_template_matches(job_id: str):
    """Rank saved templates by how well they match a job's extracted data."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    result = _load_document(job)
    if result is None:
        return _json_error("The extracted result is not available.", 409)
    matches = rank_templates(result, list_saved_templates(user_id=_uid()))
    return jsonify(
        {
            "matches": [match.as_dict() for match in matches],
            "count": len(matches),
        }
    )


@bp.get("/templates/<template_id>")
def template_detail(template_id: str):
    """Return a single saved schema template by ID."""
    try:
        template = get_saved_template(template_id, user_id=_uid())
    except TemplateError as exc:
        return _json_error(str(exc), 422)
    if template is None:
        return _json_error("Template not found.", 404)
    return jsonify(template)


@bp.post("/templates")
def templates_create():
    """Validate and save a new reusable schema template."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("Send a JSON object containing a template name and schema.")
    name = payload.get("name")
    if not isinstance(name, str):
        return _json_error("Template name is required.")
    try:
        schema = OutputSchema.model_validate(payload.get("schema"))
    except ValidationError as exc:
        return _error_json("The template schema is invalid.", 400, str(exc))
    try:
        template = save_schema_template(name, schema, user_id=_uid())
    except TemplateError as exc:
        return _json_error(str(exc))
    return jsonify(template), 201


@bp.delete("/templates/<template_id>")
def templates_delete(template_id: str):
    """Delete a saved schema template by ID."""
    if get_saved_template(template_id, user_id=_uid()) is None:
        return _json_error("Template not found.", 404)
    if not delete_schema_template(template_id, user_id=_uid()):
        return _json_error("Template not found.", 404)
    user = getattr(g, "user", None)
    if user is not None and user.get("default_template_id") == template_id:
        get_db().execute(
            "UPDATE users SET default_template_id = NULL WHERE id = ?",
            (_uid(),),
        )
        get_db().commit()
    return jsonify({"deleted": True})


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
    """Validate, store, and enqueue up to MAX_FILES_PER_UPLOAD uploaded files."""
    files = request.files.getlist("files")
    if not files:
        return _json_error("No files were uploaded.", 400)
    if len(files) > MAX_FILES_PER_UPLOAD:
        return _json_error(
            f"Upload up to {MAX_FILES_PER_UPLOAD} files at a time.", 400
        )

    processing_mode = current_processing_mode()
    if processing_mode == "online":
        remote = remote_configuration()
        if not remote["configured"]:
            return _json_error(
                f"Connected mode is active but the service is not ready. "
                f"{remote['reason']} Switch to Standard mode in Settings.",
                503,
            )

    paths = current_app.config["PATHS"]
    max_bytes = int(current_app.config["MAX_UPLOAD_MB"]) * 1024 * 1024
    max_pages = int(current_app.config["MAX_PAGES"])
    remote_max_bytes = int(current_app.config["REMOTE_MAX_UPLOAD_MB"]) * 1024 * 1024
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
            stored_name = generated_upload_name(extension)
            upload_dir = safe_job_dir(paths["uploads"], job_id)
            upload_dir.mkdir(parents=True, exist_ok=True)
            target = safe_join(upload_dir, stored_name)
            storage.save(target)

            actual_size = target.stat().st_size
            if actual_size != declared_size:
                validate_upload_metadata(original_name, actual_size, max_bytes)
            if processing_mode == "online" and actual_size > remote_max_bytes:
                raise InvalidUploadError(
                    "The connected service accepts files up to "
                    f"{remote_max_bytes // (1024 * 1024)} MB. Switch to "
                    "Standard mode for larger files."
                )

            validate_document_file(
                target,
                extension,
                max_bytes=max_bytes,
                max_pages=max_pages,
            )
            job = create_job(
                job_id,
                safe_name,
                extension,
                stored_name=stored_name,
                processing_mode=processing_mode,
                user_id=_uid(),
            )
            enqueue_job(app, job_id)
            current_job = _owned_job(job_id) or job
            created.append(job_to_dict(current_job))
        except (InvalidUploadError, UnsafePathError, IngestionError) as exc:
            error_message = str(exc)
        except Exception:  # noqa: BLE001 - one file must not abort the batch
            error_message = "This file could not be queued. Try again."

        if error_message is not None:
            _discard_upload(upload_dir)
            errors.append({"file": original_name, "error": error_message})

    payload = {
        "jobs": created,
        "count": len(created),
        "errors": errors,
        "processing_mode": processing_mode,
    }
    if not created:
        return jsonify(payload), 400
    return jsonify(payload), 201


def _stored_upload_path(job: dict) -> Path | None:
    """Return the stored upload for a job, or ``None`` when it is gone."""
    try:
        upload_dir = safe_job_dir(
            current_app.config["PATHS"]["uploads"], str(job["id"])
        )
        path = safe_join(
            upload_dir,
            str(job.get("stored_name") or job["file_name"]),
        )
    except (KeyError, UnsafePathError):
        return None
    return path if path.is_file() else None


def _requeue_job(job: dict, *, processing_mode: str | None = None) -> dict:
    """Reset a failed job to ``queued`` and submit it to the worker."""
    mode = str(processing_mode or job.get("processing_mode") or "offline")
    if mode not in {"offline", "online"}:
        mode = "offline"
    update_job(
        job["id"],
        user_id=_uid(),
        status="queued",
        progress=0,
        error=None,
        fallback_available=0,
        processing_mode=mode,
        result_path=None,
    )
    enqueue_job(current_app._get_current_object(), job["id"])
    current_job = _owned_job(job["id"]) or job
    payload = job_to_dict(current_job)
    payload.update(
        {
            "stage": _job_stage(current_job),
            "result_ready": bool(current_job.get("result_path")),
        }
    )
    return payload


@bp.post("/jobs/<job_id>/retry")
def retry_job(job_id: str):
    """Requeue a failed job using its existing stored upload."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    if job["status"] != "failed":
        return _json_error("Only failed jobs can be retried.", 409)
    if _stored_upload_path(job) is None:
        return _json_error(
            "The stored upload is no longer available. Upload the file again.",
            409,
        )
    return jsonify(_requeue_job(job))


@bp.post("/jobs/<job_id>/fallback")
def fallback_job(job_id: str):
    """Requeue a failed online job to run locally in offline mode."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    if job["status"] != "failed" or not job.get("fallback_available"):
        return _json_error("No fallback is waiting for this job.", 409)
    if _stored_upload_path(job) is None:
        return _json_error(
            "The stored upload is no longer available. Upload the file again.",
            409,
        )
    return jsonify(_requeue_job(job, processing_mode="offline"))


@bp.get("/jobs/<job_id>")
def job_status(job_id: str):
    """Return status, stage, and endpoint links for a single job."""
    job = _owned_job(job_id)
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
    """Return the raw extracted JSON result for a completed job."""
    job = _owned_job(job_id)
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
    """Serve the PNG preview or thumbnail image for a job page."""
    job = _owned_job(job_id)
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


@bp.get("/jobs/<job_id>/analysis")
def job_analysis(job_id: str):
    """Return the saved ML analysis sidecar for a job."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    analysis = load_analysis(current_app.config["DATA_DIR"], job_id)
    if analysis is None:
        return _json_error("No analysis is available for this job.", 404)
    return jsonify(analysis.model_dump(mode="json"))


@bp.post("/jobs/<job_id>/analysis")
def run_job_analysis(job_id: str):
    """Call the ML service to analyze a job's OCR result and save the output."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    if not bool(current_app.config.get("ML_ENABLED")):
        return _json_error("ML analysis is disabled.", 409)
    result = load_result(current_app.config["DATA_DIR"], job)
    if result is None:
        return _json_error("The OCR result is not ready for analysis.", 409)

    try:
        analysis = analyze_result(
            result,
            service_url=str(current_app.config.get("ML_SERVICE_URL") or ""),
            token=str(current_app.config.get("ML_SERVICE_TOKEN") or ""),
            timeout=int(current_app.config.get("ML_TIMEOUT") or 120),
        )
    except MLAnalysisClientError as exc:
        return _json_error(str(exc), 502)

    try:
        write_analysis(current_app.config["DATA_DIR"], job_id, analysis)
    except UnsafePathError:
        return _json_error("The analysis could not be saved.", 500)
    return jsonify(analysis.model_dump(mode="json"))


@bp.get("/verified-records")
def verified_records_list():
    """List verified records filtered by optional document type and field key."""
    document_type = (request.args.get("document_type") or "").strip() or None
    field_key = (request.args.get("field_key") or "").strip() or None
    try:
        records = list_verified_records(
            current_app.config["DATA_DIR"],
            document_type=document_type,
            field_key=field_key,
            user_id=_uid(),
        )
    except VerifiedRecordError as exc:
        return _json_error(str(exc), 400)
    return jsonify({"records": [record.as_dict() for record in records]})


@bp.post("/verified-records")
def verified_records_create():
    """Create a new verified record entry from the request JSON payload."""
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return _json_error("A JSON object is required.", 400)
    raw_value = payload.get("value")
    if raw_value is None:
        value = ""
    elif isinstance(raw_value, str):
        value = raw_value
    elif isinstance(raw_value, (int, float)) and not isinstance(raw_value, bool):
        value = str(raw_value)
    else:
        return _json_error("The verified value must be text or a number.", 400)

    source_job_id = payload.get("source_job_id")
    if source_job_id:
        if _owned_job(str(source_job_id)) is None:
            return _json_error("Job not found.", 404)
    try:
        record = create_verified_record(
            current_app.config["DATA_DIR"],
            document_type=str(payload.get("document_type") or "").strip(),
            field_key=str(payload.get("field_key") or "").strip(),
            value=value,
            source_job_id=source_job_id,
            verified_by=payload.get("verified_by") or "local",
            notes=payload.get("notes"),
            user_id=_uid(),
        )
    except VerifiedRecordDuplicate as exc:
        return _json_error(str(exc), 409)
    except VerifiedRecordError as exc:
        return _json_error(str(exc), 400)
    return jsonify(record.as_dict()), 201


@bp.delete("/verified-records/<record_id>")
def verified_records_delete(record_id: str):
    """Delete a verified record by ID."""
    deleted = delete_verified_record(
        current_app.config["DATA_DIR"],
        record_id,
        user_id=_uid(),
    )
    if not deleted:
        return _json_error("Verified record not found.", 404)
    return jsonify({"deleted": True})


@bp.post("/jobs/export-batch")
def export_batch_jobs():
    """Export multiple jobs as a zip of individual XLSX files."""
    payload = request.get_json(silent=True) or {}
    job_ids = payload.get("job_ids", [])
    if not isinstance(job_ids, list) or not job_ids:
        return _json_error("Send a list of job_ids to export.", 400)
    if len(job_ids) > 50:
        return _json_error("Export at most 50 jobs at a time.", 400)

    from services.validation import validate_result

    files_data = []
    for job_id in job_ids:
        job = _owned_job(job_id)
        if job is None:
            continue
        result = _load_document(job)
        if result is None or result.proposed_schema is None:
            continue

        schema = result.proposed_schema
        report = validate_result(
            result,
            schema,
            low_confidence_threshold=float(
                _low_confidence_threshold()
            ),
        )

        buffer = BytesIO()
        export_path = safe_join(
            Path(current_app.config["PATHS"]["exports"]),
            f"batch_{job_id}.xlsx",
        )
        export_workbook(
            export_path,
            result,
            schema,
            {
                "records": report.records,
                "issues": report.issues,
                "summary": report.summary(),
            },
            low_confidence_threshold=float(
                _low_confidence_threshold()
            ),
        )
        with open(export_path, "rb") as f:
            buffer.write(f.read())
        export_path.unlink(missing_ok=True)
        buffer.seek(0)
        files_data.append((f"{job_id[:8]}_{job['file_name']}.xlsx", buffer))

    if not files_data:
        return _json_error("No valid jobs to export.", 400)

    zip_buffer = BytesIO()
    with zipfile.ZipFile(zip_buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files_data:
            zf.writestr(name, data.getvalue())

    zip_buffer.seek(0)
    response = send_file(
        zip_buffer,
        mimetype="application/zip",
        as_attachment=True,
        download_name="docu-batch-export.zip",
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.post("/jobs/merge-export")
def merge_batch_export():
    """Export multiple jobs merged into one workbook (one sheet per job)."""
    payload = request.get_json(silent=True) or {}
    job_ids = payload.get("job_ids", [])
    if not isinstance(job_ids, list) or not job_ids:
        return _json_error("Send a list of job_ids to merge export.", 400)
    if len(job_ids) > 50:
        return _json_error("Export at most 50 jobs at a time.", 400)

    from openpyxl import Workbook
    from openpyxl.styles import Font

    from services.validation import validate_result

    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.title = "DocuSheet Batch Export"
    workbook.properties.creator = "DocuSheet"

    headers_font = Font(bold=True)
    used_sheet_names: set[str] = set()

    for job_id in job_ids:
        job = _owned_job(job_id)
        if job is None:
            continue
        result = _load_document(job)
        if result is None or result.proposed_schema is None:
            continue

        schema = result.proposed_schema
        report = validate_result(
            result,
            schema,
            low_confidence_threshold=float(
                _low_confidence_threshold()
            ),
        )

        records_by_sheet = {}
        for record in report.records:
            records_by_sheet.setdefault(record["sheet"], []).append(record)

        for sheet_spec in schema.sheets:
            base_name = f"{job['file_name'][:20]}_{sheet_spec.name}"
            sheet_name = _unique_sheet_name(base_name, used_sheet_names)
            sheet = workbook.create_sheet(title=sheet_name)

            headers = [column.header for column in sheet_spec.columns]
            headers = ["Source File", "Source Page"] + headers

            for col_idx, header in enumerate(headers, start=1):
                cell = sheet.cell(row=1, column=col_idx, value=header)
                cell.font = headers_font

            sheet_records = records_by_sheet.get(sheet_spec.name, [])
            for row_idx, record in enumerate(sheet_records, start=2):
                sheet.cell(row=row_idx, column=1, value=result.file_name)
                sheet.cell(
                    row=row_idx,
                    column=2,
                    value=record["cells"].get("source_page", {}).get("value", ""),
                )
                for col_idx, column in enumerate(sheet_spec.columns, start=3):
                    cell_info = record["cells"].get(column.key, {})
                    value = cell_info.get("value")
                    sheet.cell(row=row_idx, column=col_idx, value=value)

    if not workbook.sheetnames:
        workbook.close()
        return _json_error("No valid jobs to export.", 400)

    buffer = BytesIO()
    workbook.save(buffer)
    workbook.close()
    buffer.seek(0)

    response = send_file(
        buffer,
        as_attachment=True,
        download_name="docu-batch-merged.xlsx",
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response.headers["Cache-Control"] = "private, no-store"
    return response


@bp.post("/jobs/delete-batch")
def delete_batch_jobs():
    """Delete multiple jobs owned by the signed-in user."""
    payload = request.get_json(silent=True) or {}
    job_ids = payload.get("job_ids", [])
    if not isinstance(job_ids, list) or not job_ids:
        return _json_error("Send a list of job_ids to delete.", 400)
    if len(job_ids) > 50:
        return _json_error("Delete at most 50 jobs at a time.", 400)

    from services.cleanup import delete_job_files

    owned_ids = [
        job_id for job_id in job_ids if _owned_job(job_id) is not None
    ]
    wait_seconds = float(current_app.config.get("ACCOUNT_DELETE_WAIT_SECONDS") or 0)
    still_running = cancel_or_wait_jobs(owned_ids, timeout=wait_seconds)
    if still_running:
        return _json_error(
            "A selected document is still processing. Wait for it to finish, then try again.",
            409,
        )

    deleted = 0
    for job_id in owned_ids:
        delete_job_files(job_id, current_app.config["DATA_DIR"])
        if delete_user_job_row(job_id, _uid()):
            deleted += 1
    return jsonify({"deleted": deleted, "count": len(job_ids)})


@bp.delete("/jobs/<job_id>")
def delete_job(job_id: str):
    """Delete one job and all of its files."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    wait_seconds = float(current_app.config.get("ACCOUNT_DELETE_WAIT_SECONDS") or 0)
    still_running = cancel_or_wait_jobs([job_id], timeout=wait_seconds)
    if still_running:
        return _json_error(
            "This document is still processing. Wait for it to finish, then try again.",
            409,
        )
    from services.cleanup import delete_job_files

    removed = delete_job_files(job_id, current_app.config["DATA_DIR"])
    if not delete_user_job_row(job_id, _uid()):
        return _json_error("Job not found.", 404)
    return jsonify({"deleted": True, "id": job_id, "files_removed": removed})


@bp.patch("/jobs/<job_id>/label")
def rename_job(job_id: str):
    """Rename a job's display label without changing the original file name."""
    job = _owned_job(job_id)
    if job is None:
        return _json_error("Job not found.", 404)
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        payload = request.form
    raw = payload.get("label") if payload is not None else None
    if raw is None:
        raw = ""
    if not isinstance(raw, str):
        return _json_error("Label must be text.", 400)
    cleaned = " ".join(raw.split()).strip()
    if len(cleaned) > 120:
        return _json_error("Label must be 120 characters or fewer.", 400)
    if any(ord(ch) < 32 for ch in cleaned):
        return _json_error("Label contains invalid characters.", 400)
    label = cleaned or None
    update_job(job_id, user_id=_uid(), label=label)
    return jsonify({"id": job_id, "label": label, "file_name": job["file_name"]})

