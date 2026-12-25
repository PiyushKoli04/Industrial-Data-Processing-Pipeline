from __future__ import annotations

from datetime import date, datetime
from typing import Any

STATUS_META: dict[str, dict[str, str]] = {
    "queued": {"label": "Queued", "tone": "lilac", "icon": "clock"},
    "processing": {"label": "Processing", "tone": "blue", "icon": "loader"},
    "review": {"label": "Needs review", "tone": "orange", "icon": "alert"},
    "exported": {"label": "Exported", "tone": "mint", "icon": "check"},
    "failed": {"label": "Failed", "tone": "rose", "icon": "x"},
    "expired": {"label": "Expired", "tone": "slate", "icon": "archive"},
    "ready": {"label": "Ready", "tone": "mint", "icon": "check"},
}

DOCUMENT_TYPE_META: dict[str, dict[str, str]] = {
    "invoice": {"label": "Invoice", "tone": "blue", "icon": "file"},
    "receipt": {"label": "Receipt", "tone": "mint", "icon": "file"},
    "form": {"label": "Form", "tone": "lilac", "icon": "file"},
    "evaluation_sheet": {"label": "Evaluation sheet", "tone": "orange", "icon": "grid"},
    "prescription": {"label": "Prescription", "tone": "rose", "icon": "activity"},
    "financial_statement": {
        "label": "Financial statement",
        "tone": "mint",
        "icon": "stats",
    },
    "data_table": {"label": "Data table", "tone": "lilac", "icon": "grid"},
    "unknown": {"label": "Unknown type", "tone": "slate", "icon": "search"},
}


def document_type_meta(label: str | None, confidence: float | None = None) -> dict[str, object]:
    """Return UI display metadata and rounded confidence percentage for a document type label."""
    key = str(label or "unknown")
    meta = DOCUMENT_TYPE_META.get(
        key, {"label": key.replace("_", " ").title(), "tone": "slate", "icon": "file"}
    )
    if key == "unknown":
        confidence = None
    return {
        "key": key,
        "label": meta["label"],
        "tone": meta["tone"],
        "icon": meta["icon"],
        "confidence": confidence,
        "confidence_pct": round(confidence * 100) if confidence is not None else None,
        "is_unknown": key == "unknown",
    }


def status_meta(status: str) -> dict[str, str]:
    """Return UI label, tone, and icon metadata for a job status string."""
    return STATUS_META.get(
        status,
        {"label": status.replace("_", " ").title(), "tone": "slate", "icon": "file"},
    )


def format_created(value: str | None) -> str:
    """Format an ISO timestamp into a human-readable relative date and time string."""
    if not value:
        return "Unknown date"
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        return value

    delta_days = (date.today() - moment.date()).days
    if delta_days == 0:
        prefix = "Today"
    elif delta_days == 1:
        prefix = "Yesterday"
    else:
        prefix = moment.strftime("%d %b")
    return f"{prefix}, {moment.strftime('%H:%M')}"


def confidence_label(value: float | None) -> str:
    """Format a confidence score as a percentage string, or 'No score' if missing."""
    if value is None:
        return "No score"
    return f"{round(float(value) * 100)}% confidence"


def processing_mode_label(mode: str | None) -> str:
    """Return the user-facing label for offline ('Standard') or online ('Connected') mode."""
    return "Connected" if str(mode or "offline").strip().lower() == "online" else "Standard"


def job_to_dict(job: dict[str, Any]) -> dict[str, Any]:
    """Serialise a job database row into a template- and API-ready dictionary."""
    meta = status_meta(job["status"])
    mode = str(job.get("processing_mode") or "offline").strip().lower()
    if mode not in {"offline", "online"}:
        mode = "offline"
    raw_type = job.get("document_type")
    type_meta = (
        document_type_meta(raw_type, job.get("document_type_confidence"))
        if raw_type
        else None
    )
    return {
        "id": job["id"],
        "file_name": job["file_name"],
        "file_ext": job["file_ext"],
        "status": job["status"],
        "status_label": meta["label"],
        "status_tone": meta["tone"],
        "status_icon": meta["icon"],
        "progress": job["progress"],
        "pages": job["pages"],
        "confidence": job["confidence"],
        "confidence_label": confidence_label(job["confidence"]),
        "created_at": job["created_at"],
        "created_label": format_created(job["created_at"]),
        "error": job.get("error"),
        "error_message": job.get("error_message"),
        "is_sample": bool(job["is_sample"]),
        "processing_mode": mode,
        "mode_label": processing_mode_label(mode),
        "fallback_available": bool(job.get("fallback_available")),
        "consent_at": job.get("consent_at"),
        "document_type": raw_type,
        "document_type_confidence": job.get("document_type_confidence"),
        "document_type_label": type_meta["label"] if type_meta else None,
        "document_type_tone": type_meta["tone"] if type_meta else None,
        "document_type_icon": type_meta["icon"] if type_meta else None,
        "document_type_confidence_pct": (
            type_meta["confidence_pct"] if type_meta else None
        ),
        "document_type_is_unknown": (
            bool(type_meta["is_unknown"]) if type_meta else False
        ),
        "stage": job.get("stage"),
        "page_current": job.get("page_current", 0),
        "page_total": job.get("page_total", 0),
        "review_status": job.get("review_status", "needs_review"),
        "auto_approved": bool(job.get("auto_approved", 0)),
        "label": job.get("label"),
        "exported": job["status"] == "exported",
        "href": f"/jobs/{job['id']}",
    }
