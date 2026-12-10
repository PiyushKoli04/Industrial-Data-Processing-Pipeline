from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

from flask import Blueprint, abort, current_app, redirect, render_template, url_for

from config import BASE_DIR
from db import get_day_counts, get_job, get_stats, list_jobs, list_templates
from services.classifier import check_training_readiness
from services.formatting import (
    confidence_label,
    document_type_meta,
    format_created,
    status_meta,
)
from services.labels import LabelError, load_labels
from services.ocr import find_tesseract, ocria_model_status
from services.storage import UnsafePathError, safe_join

bp = Blueprint("pages", __name__)


def _today_label() -> str:
    today = date.today()
    return f"{today.strftime('%A')}, {today.day} {today.strftime('%B')}"


def _week_days() -> list[dict[str, object]]:
    today = date.today()
    start = today - timedelta(days=6)
    counts = get_day_counts(start.isoformat(), today.isoformat())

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
    jobs = list_jobs(limit=50)
    return render_template(
        "index.html",
        jobs=jobs,
        days=_week_days(),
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
        else:
            engine_label = "Tesseract OCR"
            if psm:
                engine_label += f" · PSM {psm}"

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
                "image_url": url_for(
                    "api.job_page", job_id=job["id"], page_number=number
                ),
                "thumb_url": url_for(
                    "api.job_page",
                    job_id=job["id"],
                    page_number=number,
                    thumb=1,
                ),
            }
        )

    return result, pages


def _document_type_meta(result: dict | None) -> dict[str, object]:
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
    job = get_job(job_id)
    if job is None:
        abort(404)

    result, page_items = _job_artifacts(job)

    message = {
        "queued": "This document is waiting for the local worker. This page updates automatically.",
        "processing": "The local worker is reading pages and extracting text. This page updates automatically.",
        "review": "Extraction is complete. Review the values, adjust the schema and export to Excel.",
        "exported": "A workbook has been exported. Edit values or re-export at any time.",
        "failed": job.get("error") or "This document could not be processed.",
        "expired": "Source files were removed after the retention period.",
    }.get(job["status"], "No further detail is available yet.")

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
    )


@bp.get("/jobs/<job_id>/review")
def review(job_id: str):
    job = get_job(job_id)
    if job is None:
        abort(404)
    result, page_items = _job_artifacts(job)
    if result is None:
        return redirect(url_for("pages.job_detail", job_id=job_id))

    return render_template(
        "review.html",
        job=job,
        meta=status_meta(job["status"]),
        created_label=format_created(job["created_at"]),
        confidence_label=confidence_label(job["confidence"]),
        result=result,
        pages=page_items,
        document_type=_document_type_meta(result),
        low_confidence_threshold=float(
            current_app.config["LOW_CONFIDENCE_THRESHOLD"]
        ),
    )


@bp.get("/templates")
def templates():
    rows = list_templates()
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
    data = get_stats()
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
    source = str(current_app.config.get("SCHEMA_SUGGESTER") or "rules").lower()
    if source == "local":
        model = str(current_app.config.get("LOCAL_LLM_MODEL") or "").strip()
        if not model:
            return "Local model selected · not configured · rules fallback"
        return f"Local model · {model}"
    if source == "hosted":
        if not bool(current_app.config.get("HOSTED_LLM_ENABLED")):
            return "Hosted disabled · rules fallback"
        model = str(current_app.config.get("HOSTED_LLM_MODEL") or "").strip()
        return f"Hosted model · {model or 'not configured'}"
    return "Rules · fully offline"


@bp.get("/settings")
def settings():
    tesseract = find_tesseract(current_app.config.get("TESSERACT_CMD") or "")
    backend = str(current_app.config.get("OCR_BACKEND") or "auto").strip().lower()
    backend = backend.replace("_", "-")
    ocria_ok, ocria_detail = ocria_model_status()

    if backend in {"ocria", "ocria-nano", "liteparse"}:
        ocr_engine = "OCRia-nano-1" if ocria_ok else "OCRia-nano-1 unavailable"
        ocr_path = ocria_detail
        ocr_backend = "ocria-nano (required)"
    elif backend == "auto" and ocria_ok:
        ocr_engine = "OCRia-nano-1"
        ocr_path = ocria_detail
        ocr_backend = "auto (OCRia-nano + Tesseract fallback)"
    else:
        ocr_engine = "Tesseract" if tesseract else "Tesseract not found"
        ocr_path = str(tesseract) if tesseract else "Set TESSERACT_CMD"
        ocr_backend = "tesseract" if tesseract else "tesseract (not found)"

    return render_template(
        "settings.html",
        settings={
            "mode": "Offline",
            "ocr_engine": ocr_engine,
            "ocr_path": ocr_path,
            "ocr_backend": ocr_backend,
            "ocr_language": current_app.config["OCR_LANGUAGE"],
            "ocr_dpi": current_app.config["OCR_DPI"],
            "retention_hours": current_app.config["RETENTION_HOURS"],
            "max_upload_mb": current_app.config["MAX_UPLOAD_MB"],
            "max_pages": current_app.config["MAX_PAGES"],
            "low_confidence_threshold": current_app.config["LOW_CONFIDENCE_THRESHOLD"],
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
        },
    )
