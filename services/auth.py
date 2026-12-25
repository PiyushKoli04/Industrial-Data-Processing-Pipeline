"""Flask-Login user wrapper and redirect helpers."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit

from flask_login import UserMixin

from services.accounts import get_user_by_id


class User(UserMixin):
    """Lightweight wrapper around one row from ``users``."""

    def __init__(self, row: dict) -> None:
        self._row = dict(row)
        self.id = self._row["id"]
        self.email = self._row["email"]
        self.name = self._row.get("name") or self.email.split("@", 1)[0]
        self.is_admin = bool(self._row.get("is_admin"))
        self.email_verified_at = self._row.get("email_verified_at")
        self.pending_email = self._row.get("pending_email")
        self.avatar_filename = self._row.get("avatar_filename")
        self.default_template_id = self._row.get("default_template_id")
        self.low_confidence_threshold = self._row.get("low_confidence_threshold")
        self.retention_days = self._row.get("retention_days")
        self.auth_version = int(self._row.get("auth_version") or 1)
        self.created_at = self._row.get("created_at")

    @property
    def email_verified(self) -> bool:
        return bool(self.email_verified_at)

    def get_id(self) -> str:
        return self.id

    def is_admin_user(self) -> bool:
        return self.is_admin


def load_user(user_id: str) -> User | None:
    row = get_user_by_id(user_id)
    return User(row) if row is not None else None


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


def iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")
