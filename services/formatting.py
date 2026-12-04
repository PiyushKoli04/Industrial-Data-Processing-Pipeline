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
}


def status_meta(status: str) -> dict[str, str]:
    return STATUS_META.get(
        status,
        {"label": status.replace("_", " ").title(), "tone": "slate", "icon": "file"},
    )


def format_created(value: str | None) -> str:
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
    if value is None:
        return "No score"
    return f"{round(float(value) * 100)}% confidence"


def job_to_dict(job: dict[str, Any]) -> dict[str, Any]:
    meta = status_meta(job["status"])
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
        "error": job["error"],
        "is_sample": bool(job["is_sample"]),
        "href": f"/jobs/{job['id']}",
    }
