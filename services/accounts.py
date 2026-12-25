"""User accounts, one-time email tokens and login lockout tracking."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from db import get_db

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_EMAIL_LENGTH = 254
MAX_NAME_LENGTH = 100
USER_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")

_USER_FIELDS = {
    "email",
    "name",
    "password_hash",
    "avatar_filename",
    "default_template_id",
    "low_confidence_threshold",
    "retention_days",
    "email_verified_at",
    "pending_email",
    "is_admin",
    "auth_version",
}


def _now() -> datetime:
    return datetime.now()


def _iso(value: datetime) -> str:
    return value.isoformat(timespec="seconds")


def normalize_email(email: Any) -> str:
    return str(email or "").strip().lower()


def validate_email(email: str) -> bool:
    return (
        bool(email)
        and len(email) <= MAX_EMAIL_LENGTH
        and EMAIL_PATTERN.fullmatch(email) is not None
    )


def clean_name(name: Any, *, fallback: str = "") -> str:
    cleaned = " ".join(str(name or "").split()).strip()
    if not cleaned:
        return fallback
    return cleaned[:MAX_NAME_LENGTH]


def _row_to_dict(row: Any) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


def get_user_by_id(user_id: str) -> dict[str, Any] | None:
    if not USER_ID_PATTERN.fullmatch(str(user_id or "")):
        return None
    row = get_db().execute(
        "SELECT * FROM users WHERE id = ?", (str(user_id),)
    ).fetchone()
    return _row_to_dict(row)


def get_user_by_email(email: str) -> dict[str, Any] | None:
    row = get_db().execute(
        "SELECT * FROM users WHERE email = ?", (normalize_email(email),)
    ).fetchone()
    return _row_to_dict(row)


def count_users() -> int:
    return int(get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0])


def create_user(
    email: str,
    name: str,
    password_hash: str,
    *,
    is_admin: bool | None = None,
    email_verified: bool = False,
) -> dict[str, Any]:
    normalized = normalize_email(email)
    now = _iso(_now())
    if is_admin is None:
        is_admin = count_users() == 0
    user_id = uuid.uuid4().hex
    db = get_db()
    db.execute(
        """
        INSERT INTO users (
            id, email, name, password_hash, is_admin, email_verified_at,
            created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            user_id,
            normalized,
            clean_name(name, fallback=normalized.split("@", 1)[0]),
            password_hash,
            1 if is_admin else 0,
            now if email_verified else None,
            now,
            now,
        ),
    )
    db.commit()
    user = get_user_by_id(user_id)
    if user is None:  # pragma: no cover - defensive
        raise RuntimeError("user was not created")
    return user


def update_user(user_id: str, **fields: Any) -> dict[str, Any] | None:
    updates = {key: value for key, value in fields.items() if key in _USER_FIELDS}
    if not updates:
        return get_user_by_id(user_id)
    updates["updated_at"] = _iso(_now())
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db = get_db()
    db.execute(
        f"UPDATE users SET {assignments} WHERE id = ?",
        (*updates.values(), user_id),
    )
    db.commit()
    return get_user_by_id(user_id)


def bump_auth_version(user_id: str) -> int | None:
    db = get_db()
    db.execute(
        "UPDATE users SET auth_version = auth_version + 1, updated_at = ? WHERE id = ?",
        (_iso(_now()), user_id),
    )
    db.commit()
    row = db.execute(
        "SELECT auth_version FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    return int(row["auth_version"]) if row else None


def delete_user(user_id: str) -> None:
    db = get_db()
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()


# -- one-time email tokens -------------------------------------------------


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def create_email_token(
    user_id: str,
    purpose: str,
    expires_minutes: int,
    *,
    new_email: str | None = None,
) -> str:
    """Create a single-use token, store only its hash and return the token."""
    token = secrets.token_urlsafe(32)
    now = _now()
    db = get_db()
    # A new token invalidates older unused tokens of the same purpose.
    db.execute(
        "UPDATE email_tokens SET used_at = ? "
        "WHERE user_id = ? AND purpose = ? AND used_at IS NULL",
        (_iso(now), user_id, purpose),
    )
    db.execute(
        """
        INSERT INTO email_tokens (
            id, user_id, purpose, token_hash, new_email, expires_at, used_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
        """,
        (
            uuid.uuid4().hex,
            user_id,
            purpose,
            _token_hash(token),
            normalize_email(new_email) if new_email else None,
            _iso(now + timedelta(minutes=max(1, int(expires_minutes)))),
            _iso(now),
        ),
    )
    db.commit()
    return token


def peek_email_token(token: str, purpose: str) -> dict[str, Any] | None:
    """Return an unused, unexpired token row without consuming it."""
    if not token:
        return None
    digest = _token_hash(token)
    now = _iso(_now())
    row = get_db().execute(
        """
        SELECT * FROM email_tokens
        WHERE token_hash = ? AND purpose = ? AND used_at IS NULL AND expires_at > ?
        """,
        (digest, purpose, now),
    ).fetchone()
    return dict(row) if row else None


def consume_email_token(token: str, purpose: str) -> dict[str, Any] | None:
    """Atomically mark a valid unused, unexpired token as used."""
    if not token:
        return None
    digest = _token_hash(token)
    now = _iso(_now())
    db = get_db()
    cursor = db.execute(
        """
        UPDATE email_tokens
        SET used_at = ?
        WHERE token_hash = ? AND purpose = ? AND used_at IS NULL AND expires_at > ?
        """,
        (now, digest, purpose, now),
    )
    db.commit()
    if cursor.rowcount != 1:
        return None
    row = db.execute(
        "SELECT * FROM email_tokens WHERE token_hash = ?", (digest,)
    ).fetchone()
    return dict(row) if row else None


def delete_email_tokens_for_user(user_id: str) -> None:
    db = get_db()
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
    db.commit()


# -- login lockout (per email across all IPs) ------------------------------


def _cutoff(minutes: int, now: datetime | None = None) -> str:
    current = now or _now()
    return _iso(current - timedelta(minutes=max(1, int(minutes))))


def lockout_remaining_seconds(
    email: str,
    *,
    threshold: int = 5,
    window_minutes: int = 15,
    lock_minutes: int = 15,
    now: datetime | None = None,
) -> int:
    normalized = normalize_email(email)
    if not normalized:
        return 0
    current = now or _now()
    db = get_db()
    rows = db.execute(
        "SELECT attempted_at FROM login_failures "
        "WHERE email = ? AND attempted_at >= ? ORDER BY attempted_at DESC",
        (normalized, _cutoff(window_minutes, current)),
    ).fetchall()
    if len(rows) < int(threshold):
        return 0
    try:
        latest = datetime.fromisoformat(rows[0]["attempted_at"])
    except (TypeError, ValueError):
        return 0
    until = latest + timedelta(minutes=max(1, int(lock_minutes)))
    remaining = (until - current).total_seconds()
    return int(remaining) if remaining > 0 else 0


def record_login_failure(
    email: str,
    ip: str,
    *,
    threshold: int = 5,
    window_minutes: int = 15,
    lock_minutes: int = 15,
) -> None:
    normalized = normalize_email(email)
    if not normalized:
        return
    current = _now()
    db = get_db()
    db.execute(
        "INSERT INTO login_failures (email, ip, attempted_at) VALUES (?, ?, ?)",
        (normalized, str(ip or "")[:64], _iso(current)),
    )
    # Bound table growth: remove rows older than the lookback window.
    retention = max(int(window_minutes), int(lock_minutes)) * 2
    db.execute(
        "DELETE FROM login_failures WHERE attempted_at < ?",
        (_cutoff(retention, current),),
    )
    db.commit()


def clear_login_failures(email: str) -> None:
    normalized = normalize_email(email)
    if not normalized:
        return
    db = get_db()
    db.execute("DELETE FROM login_failures WHERE email = ?", (normalized,))
    db.commit()


def clear_all_login_failures() -> None:
    db = get_db()
    db.execute("DELETE FROM login_failures")
    db.commit()
