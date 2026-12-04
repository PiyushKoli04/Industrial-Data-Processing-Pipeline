from __future__ import annotations

import json
from datetime import date, timedelta

from flask import Blueprint, abort, current_app, render_template

from db import get_day_counts, get_job, get_stats, list_jobs, list_templates
from services.formatting import confidence_label, format_created, status_meta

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


@bp.get("/jobs/<job_id>")
def job_detail(job_id: str):
    job = get_job(job_id)
    if job is None:
        abort(404)

    message = {
        "queued": "This document is waiting in the queue. The ingestion and OCR pipeline arrives in Phase 1.",
        "processing": "OCR progress, page thumbnails and extracted text arrive in Phase 1.",
        "review": "The editable review grid and schema editor arrive in Phase 2.",
        "exported": "The workbook download and validation summary arrive in Phase 2.",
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
    )


@bp.get("/templates")
def templates():
    rows = list_templates()
    cards = []
    for row in rows:
        column_count = 0
        try:
            schema = json.loads(row["schema_json"])
            column_count = sum(len(sheet.get("columns", [])) for sheet in schema.get("sheets", []))
        except (ValueError, TypeError, AttributeError):
            column_count = 0
        cards.append(
            {
                **row,
                "column_count": column_count,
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


@bp.get("/settings")
def settings():
    return render_template(
        "settings.html",
        settings={
            "mode": "Offline",
            "ocr_engine": "Tesseract (English)",
            "ocr_dpi": current_app.config["OCR_DPI"],
            "retention_hours": current_app.config["RETENTION_HOURS"],
            "max_upload_mb": current_app.config["MAX_UPLOAD_MB"],
            "low_confidence_threshold": current_app.config["LOW_CONFIDENCE_THRESHOLD"],
            "data_dir": current_app.config["DATA_DIR"],
            "version": current_app.config["APP_VERSION"],
        },
    )
