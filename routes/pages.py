from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from flask import Blueprint, abort, current_app, g, redirect, render_template, request, url_for

from config import BASE_DIR
from db import (
    count_jobs,
    get_db,
    get_day_counts,
    get_job,
    get_stats,
    list_jobs,
    list_templates,
    get_setting,
)
from services.classifier import check_training_readiness
from services.formatting import (
    confidence_label,
    document_type_meta,
    format_created,
    job_to_dict,
    processing_mode_label,
    status_meta,
)
from services.labels import LabelError, load_labels
from services.ocr import find_tesseract, ocria_model_status
from services.processing_mode import current_processing_mode, remote_configuration
from services.retention import expires_at, retention_hours_for_user
from services.storage import UnsafePathError, safe_job_dir, safe_join

bp = Blueprint("pages", __name__)


def _uid() -> int | None:
    """Return the signed-in user's integer ID, or None without user auth."""
    user = getattr(g, "user", None)
    if user is None:
        return None
    return int(user["id"])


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


def _today_label() -> str:
    """Format today's date as a human-readable heading string."""
    today = date.today()
    return f"{today.strftime('%A')}, {today.day} {today.strftime('%B')}"


def _get_setting(key: str, default: str | None = None) -> str | None:
    """Read one persisted application setting from the request database."""
    from db import get_setting as _get_setting_direct
    return _get_setting_direct(get_db(), key, default)


def _week_days(user_id: int | None = None) -> list[dict[str, object]]:
    """Build daily job count summaries for the trailing seven days."""
    today = date.today()
    start = today - timedelta(days=6)
    counts = get_day_counts(start.isoformat(), today.isoformat(), user_id=user_id)

    days: list[dict[str, object]] = []
    for offset in range(7):
        day = start + timedelta(days=offset)
        days.append(
            {
                "iso": day.isoformat(),
                "weekday": day.strftime("%a"),
                "day": day.day,
                "month": day.strftime("%b"),
                "count": counts.get(day.isoformat(), 0),
                "full_label": day.strftime("%A, %d %B"),
                "is_today": day == today,
            }
        )
    return days


@bp.get("/")
def home():
    """Render the home dashboard with recent jobs and seven-day counts."""
    jobs = list_jobs(limit=50, user_id=_uid())
    for job in jobs:
        job["doc_type"] = (
            document_type_meta(job["document_type"], job.get("document_type_confidence"))
            if job.get("document_type")
            else None
        )
    return render_template(
        "index.html",
        jobs=jobs,
        days=_week_days(_uid()),
        today_label=_today_label(),
        status_meta=status_meta,
    )


def _job_artifacts(job: dict) -> tuple[dict | None, list[dict]]:
    """Load the versioned result plus UI-only page metadata."""
    data_dir = Path(current_app.config["DATA_DIR"])
    result = None
    result_path = job.get("result_path")
    if result_path:
        try:
            path = safe_join(data_dir, result_path)
            if path.is_file():
                result = json.loads(path.read_text(encoding="utf-8"))
        except (UnsafePathError, OSError, ValueError):
            result = None

    meta_pages: dict[int, dict] = {}
    try:
        meta_path = safe_join(data_dir, "results", f"{job['id']}.meta.json")
        if meta_path.is_file():
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            meta_pages = {
                int(item["page"]): item
                for item in meta.get("pages", [])
                if "page" in item
            }
    except (UnsafePathError, OSError, ValueError, TypeError):
        meta_pages = {}

    if result is None:
        return None, []

    try:
        pages_dir = safe_job_dir(current_app.config["PATHS"]["pages"], job["id"])
    except (UnsafePathError, KeyError):
        pages_dir = None

    pages: list[dict] = []
    for raw_page in result.get("pages", []):
        try:
            number = int(raw_page.get("page_number", 0))
        except (TypeError, ValueError):
            continue
        if number < 1:
            continue

        page_meta = meta_pages.get(number, {})
        words = raw_page.get("words") or []
        confidence = page_meta.get("confidence")
        if confidence is None and words:
            confidence = sum(
                float(word.get("confidence", 0.0)) for word in words
            ) / len(words)
        if confidence is None:
            confidence = 0.0

        engine = page_meta.get("engine", "tesseract")
        psm = page_meta.get("psm")
        if engine == "embedded":
            engine_label = "Embedded PDF text"
        elif engine in {"ocria-nano", "ocria", "liteparse"}:
            engine_label = "OCRia-nano OCR (handwriting)"
        elif engine == "remote":
            engine_label = "Connected service"
        else:
            engine_label = "Tesseract OCR"
            if psm:
                engine_label += f" · PSM {psm}"

        image_available = False
        thumb_available = False
        if pages_dir is not None:
            image_available = (pages_dir / f"page-{number:03d}.png").is_file()
            thumb_available = (
                pages_dir / f"page-{number:03d}-thumb.png"
            ).is_file()

        pages.append(
            {
                "number": number,
                "width": raw_page.get("width", 0),
                "height": raw_page.get("height", 0),
                "text": raw_page.get("text", ""),
                "word_count": len(words),
                "confidence": round(float(confidence), 5),
                "confidence_label": confidence_label(confidence),
                "engine": engine,
                "engine_label": engine_label,
                "skew_angle": page_meta.get("skew_angle", 0.0),
                "image_available": image_available,
                "thumb_available": thumb_available,
                "image_url": (
                    url_for(
                        "api.job_page", job_id=job["id"], page_number=number
                    )
                    if image_available
                    else None
                ),
                "thumb_url": (
                    url_for(
                        "api.job_page",
                        job_id=job["id"],
                        page_number=number,
                        thumb=1,
                    )
                    if thumb_available
                    else None
                ),
            }
        )

    return result, pages


def _document_type_meta(result: dict | None) -> dict[str, object]:
    """Extract formatted document type metadata from a raw result dictionary."""
    payload = (result or {}).get("document_type") or {}
    label = payload.get("label") if isinstance(payload, dict) else "unknown"
    confidence = payload.get("confidence") if isinstance(payload, dict) else None
    try:
        confidence_value = float(confidence) if confidence is not None else None
    except (TypeError, ValueError):
        confidence_value = None
    return document_type_meta(str(label or "unknown"), confidence_value)


@bp.get("/jobs/<job_id>")
def job_detail(job_id: str):
    """Render the status and extracted pages detail view for a job."""
    job = get_job(job_id, user_id=_uid())
    if job is None:
        abort(404)

    result, page_items = _job_artifacts(job)
    mode = str(job.get("processing_mode") or "offline").strip().lower()
    if mode not in {"offline", "online"}:
        mode = "offline"
    messages = {
        "queued": (
            "This document is waiting for the worker. It has already been "
            "queued and will be uploaded only when the worker starts."
            if mode == "online"
            else "This document is waiting for the worker. This page updates automatically."
        ),
        "processing": (
            "The upload is being processed by the connected service. "
            "This page updates automatically."
            if mode == "online"
            else "Pages are being read and text is being extracted. "
            "This page updates automatically."
        ),
        "review": "Extraction is complete. Review the values, adjust the schema and export to Excel.",
        "exported": "A workbook has been exported. Edit values or re-export at any time.",
        "failed": job.get("error") or "This document could not be processed.",
        "expired": "Source files were removed after the retention period.",
    }
    message = messages.get(job["status"], "No further detail is available yet.")
    images_available = any(
        bool(page.get("image_available")) for page in page_items
    )

    return render_template(
        "job_detail.html",
        job=job,
        meta=status_meta(job["status"]),
        created_label=format_created(job["created_at"]),
        confidence_label=confidence_label(job["confidence"]),
        message=message,
        result=result,
        pages=page_items,
        document_type=_document_type_meta(result),
        processing_mode=mode,
        mode_label=processing_mode_label(mode),
        fallback_available=bool(job.get("fallback_available")),
        images_available=images_available,
    )


@bp.get("/jobs/<job_id>/review")
def review(job_id: str):
    """Render the interactive review workspace for a completed job."""
    job = get_job(job_id, user_id=_uid())
    if job is None:
        abort(404)
    result, page_items = _job_artifacts(job)
    if result is None:
        return redirect(url_for("pages.job_detail", job_id=job_id))

    mode = str(job.get("processing_mode") or "offline").strip().lower()
    if mode not in {"offline", "online"}:
        mode = "offline"
    return render_template(
        "review.html",
        job=job,
        meta=status_meta(job["status"]),
        created_label=format_created(job["created_at"]),
        confidence_label=confidence_label(job["confidence"]),
        result=result,
        pages=page_items,
        document_type=_document_type_meta(result),
        processing_mode=mode,
        mode_label=processing_mode_label(mode),
        images_available=any(
            bool(page.get("image_available")) for page in page_items
        ),
        low_confidence_threshold=_low_confidence_threshold(),
    )


@bp.get("/templates")
def templates():
    """Render the saved schema templates listing page."""
    rows = list_templates(user_id=_uid())
    cards = []
    for row in rows:
        column_count = 0
        sheet_count = 0
        try:
            schema = json.loads(row["schema_json"])
            sheets = schema.get("sheets", [])
            sheet_count = len(sheets)
            column_count = sum(len(sheet.get("columns", [])) for sheet in sheets)
        except (ValueError, TypeError, AttributeError):
            column_count = 0
        cards.append(
            {
                **row,
                "column_count": column_count,
                "sheet_count": sheet_count,
                "created_label": format_created(row["created_at"]),
            }
        )
    return render_template("templates.html", templates=cards)


@bp.get("/stats")
def stats():
    """Render aggregate processing statistics and status breakdowns."""
    data = get_stats(user_id=_uid())
    breakdown = [
        {
            "status": status,
            "count": data["status_counts"].get(status, 0),
            "meta": status_meta(status),
        }
        for status in ("review", "exported", "processing", "queued", "failed", "expired")
    ]
    return render_template("stats.html", stats=data, breakdown=breakdown)


def _classifier_status() -> str:
    """Return a short status summary for the document classifier readiness."""
    labels_path = Path(BASE_DIR) / "labels" / "documents.jsonl"
    if not labels_path.is_file():
        return "Rules baseline · no label file"
    try:
        labels = load_labels(labels_path, Path(BASE_DIR), require_files=False)
    except LabelError:
        return "Rules baseline · label file invalid"
    readiness = check_training_readiness(labels)
    if readiness.ready:
        return "Ready to train · verified-sample gate met"
    verified = readiness.support.verified_count
    required = sum(readiness.support.required.values())
    return f"Rules baseline · {verified}/{required} verified labels"


def _suggester_status() -> str:
    """Return a short status summary for the configured schema suggester."""
    source = str(current_app.config.get("SCHEMA_SUGGESTER") or "rules").lower()
    if source == "local":
        model = str(current_app.config.get("LOCAL_LLM_MODEL") or "").strip()
        if not model:
            return "Built-in model selected · not configured · rules fallback"
        return f"Built-in model · {model}"
    if source == "hosted":
        if not bool(current_app.config.get("HOSTED_LLM_ENABLED")):
            return "Hosted disabled · rules fallback"
        model = str(current_app.config.get("HOSTED_LLM_MODEL") or "").strip()
        return f"Hosted model · {model or 'not configured'}"
    return "Rules · built-in"


@bp.get("/settings")
def settings():
    """Render the settings page showing mode, OCR, limits, and diagnostics."""
    tesseract = find_tesseract(current_app.config.get("TESSERACT_CMD") or "")
    backend = str(current_app.config.get("OCR_BACKEND") or "auto").strip().lower()
    backend = backend.replace("_", "-")
    ocria_ok, ocria_detail = ocria_model_status()
    fast_confidence = float(current_app.config.get("OCR_FAST_CONFIDENCE", 0.93))

    if backend in {"ocria", "ocria-nano", "liteparse"}:
        ocr_engine = "OCRia-nano-1" if ocria_ok else "OCRia-nano-1 unavailable"
        ocr_path = ocria_detail
        ocr_backend = "ocria-nano (required)"
    elif backend == "auto" and ocria_ok:
        ocr_engine = "Auto · Tesseract + OCRia-nano"
        ocr_path = ocria_detail
        ocr_backend = (
            f"auto (Tesseract first at ≥ {fast_confidence:.0%} confidence, "
            "OCRia-nano otherwise)"
        )
    elif backend == "auto":
        ocr_engine = "Tesseract" if tesseract else "Tesseract not found"
        ocr_path = str(tesseract) if tesseract else "Set TESSERACT_CMD"
        ocr_backend = "auto (Tesseract only · OCRia-nano unavailable)"
    else:
        ocr_engine = "Tesseract" if tesseract else "Tesseract not found"
        ocr_path = str(tesseract) if tesseract else "Set TESSERACT_CMD"
        ocr_backend = "tesseract" if tesseract else "tesseract (not found)"

    mode = current_processing_mode()
    remote = remote_configuration()
    return render_template(
        "settings.html",
        is_admin=bool(
            getattr(g, "user", None) is None
            or getattr(g, "user").get("is_admin")
        ),
        settings={
            "mode": "Connected" if mode == "online" else "Standard",
            "mode_key": mode,
            "remote": remote,
            "remote_token_configured": bool(
                str(current_app.config.get("REMOTE_SERVICE_TOKEN") or "").strip()
            ),
            "remote_verify_tls": bool(
                current_app.config.get("REMOTE_VERIFY_TLS", True)
            ),
            "ocr_engine": ocr_engine,
            "ocr_path": ocr_path,
            "ocr_backend": ocr_backend,
            "ocr_fast_confidence": fast_confidence,
            "ocr_language": current_app.config["OCR_LANGUAGE"],
            "ocr_dpi": current_app.config["OCR_DPI"],
            "retention_hours": current_app.config["RETENTION_HOURS"],
            "max_upload_mb": current_app.config["MAX_UPLOAD_MB"],
            "max_pages": current_app.config["MAX_PAGES"],
            "low_confidence_threshold": _low_confidence_threshold(),
            "classification_confidence_threshold": current_app.config[
                "CLASSIFICATION_CONFIDENCE_THRESHOLD"
            ],
            "classifier_status": _classifier_status(),
            "suggester_status": _suggester_status(),
            "suggestion_include_text": bool(
                current_app.config.get("SCHEMA_SUGGESTION_INCLUDE_TEXT")
            ),
            "data_dir": current_app.config["DATA_DIR"],
            "version": current_app.config["APP_VERSION"],
            "auto_approve": _get_setting("auto_approve", "0"),
            "auto_approve_threshold": current_app.config.get(
                "AUTO_APPROVE_THRESHOLD", 0.85
            ),
        },
    )


@bp.get("/history")
def history():
    """Render the signed-in user's searchable, paginated document history."""
    user_row = get_db().execute(
        "SELECT retention_days FROM users WHERE id = ?", (_uid(),)
    ).fetchone()
    user_retention_days = user_row["retention_days"] if user_row else None
    base_hours = float(current_app.config.get("RETENTION_HOURS", 24))
    max_days = int(current_app.config.get("MAX_USER_RETENTION_DAYS", 90) or 90)

    search = (request.args.get("q") or "").strip()[:100]
    status = (request.args.get("status") or "").strip()
    if status and status not in (
        "queued",
        "processing",
        "review",
        "ready",
        "exported",
        "failed",
        "expired",
    ):
        status = ""
    date_from = (request.args.get("date_from") or "").strip()
    date_to = (request.args.get("date_to") or "").strip()
    error = None
    for value in (date_from, date_to):
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                error = "Use YYYY-MM-DD for date filters."
                date_from = ""
                date_to = ""
                break
    exported_raw = (request.args.get("exported") or "").strip().lower()
    exported = (
        True
        if exported_raw in {"1", "true", "yes"}
        else (False if exported_raw in {"0", "false", "no"} else None)
    )

    try:
        page = max(1, int(request.args.get("page") or 1))
    except (TypeError, ValueError):
        page = 1
    per_page = 10
    filters = {
        "user_id": _uid(),
        "search": search or None,
        "status": status or None,
        "date_from": date_from or None,
        "date_to": date_to or None,
        "exported": exported,
    }
    total = count_jobs(**filters)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    rows = list_jobs(
        limit=per_page,
        offset=(page - 1) * per_page,
        **filters,
    )
    jobs = []
    for row in rows:
        payload = job_to_dict(row)
        job_expires = expires_at(
            row.get("created_at"), base_hours, user_retention_days, max_days
        )
        payload["label"] = row.get("label")
        payload["exported"] = row.get("status") == "exported"
        payload["expires_at"] = job_expires
        payload["review_url"] = (
            url_for("pages.review", job_id=row["id"])
            if row.get("result_path")
            else url_for("pages.job_detail", job_id=row["id"])
        )
        payload["can_export"] = bool(row.get("result_path"))
        payload["export_url"] = url_for("api.export_job", job_id=row["id"])
        jobs.append(payload)

    def _page_url(number: int) -> str:
        args = {"page": number}
        if search:
            args["q"] = search
        if status:
            args["status"] = status
        if date_from:
            args["date_from"] = date_from
        if date_to:
            args["date_to"] = date_to
        if exported_raw:
            args["exported"] = exported_raw
        return url_for("pages.history", **args)

    return render_template(
        "history.html",
        jobs=jobs,
        total=total,
        page=page,
        pages=pages,
        per_page=per_page,
        prev_url=_page_url(page - 1) if page > 1 else None,
        next_url=_page_url(page + 1) if page < pages else None,
        filters={
            "q": search,
            "status": status,
            "date_from": date_from,
            "date_to": date_to,
            "exported": exported_raw,
        },
        error=error,
        base_retention_hours=base_hours,
        retention_hours=retention_hours_for_user(
            current_app.config,
            {"retention_days": user_retention_days},
        ),
        user_retention_days=user_retention_days,
        max_retention_days=max_days,
    )
