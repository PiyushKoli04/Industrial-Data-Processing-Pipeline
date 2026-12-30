"""Authentication helpers and safe redirect utilities."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

from services.accounts import get_user_by_id


def safe_next_url(target: str | None) -> str:
    """Allow only same-site relative paths for the ``next`` parameter."""
    if not target:
        return ""
    candidate = str(target).strip()
    if not candidate.startswith("/") or candidate.startswith("//"):
        return ""
    if "\\" in candidate or any(ord(ch) < 32 for ch in candidate):
        return ""
    parsed = urlsplit(candidate)
    if parsed.scheme or parsed.netloc:
        return ""
    if not candidate.startswith("/"):
        return ""
    return candidate


def get_user_row(user_id: object) -> dict | None:
    return get_user_by_id(user_id)


def iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")
