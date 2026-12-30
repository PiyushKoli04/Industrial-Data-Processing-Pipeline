"""User accounts, one-time email tokens and login lockout tracking."""

from __future__ import annotations

import hashlib
import re
import secrets
import uuid
from datetime import datetime, timedelta
from typing import Any

from db import (
    bump_auth_version as _bump_auth_version,
    count_users as _count_users,
    create_local_user,
    delete_local_user_rows,
    get_db,
    get_user_by_email as _get_user_by_email,
    get_user_by_id as _get_user_by_id,
    update_user as _update_user,
)

EMAIL_PATTERN = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
MAX_EMAIL_LENGTH = 254
MAX_NAME_LENGTH = 100
USER_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")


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


def get_user_by_id(user_id: Any) -> dict[str, Any] | None:
    if str(user_id or "").strip() == "":
        return None
    try:
        # Integer IDs are the supported schema. Non-numeric IDs simply miss.
        key = int(user_id)
    except (TypeError, ValueError):
        return None
    return _get_user_by_id(key)


def get_user_by_email(email: str) -> dict[str, Any] | None:
    return _get_user_by_email(normalize_email(email))


def count_users() -> int:
    return _count_users()


def create_user(
    email: str,
    name: str,
    password_hash: str,
    *,
    is_admin: bool | None = None,
    email_verified: bool = False,
) -> dict[str, Any]:
    normalized = normalize_email(email)
    return create_local_user(
        normalized,
        clean_name(name, fallback=normalized.split("@", 1)[0]),
        password_hash=password_hash,
        is_admin=is_admin,
        email_verified=email_verified,
    )


def update_user(user_id: Any, **fields: Any) -> dict[str, Any] | None:
    try:
        key = int(user_id)
    except (TypeError, ValueError):
        return None
    return _update_user(key, **fields)


def bump_auth_version(user_id: Any) -> int | None:
    try:
        key = int(user_id)
    except (TypeError, ValueError):
        return None
    return _bump_auth_version(key)


def delete_user(user_id: Any) -> None:
    try:
        key = int(user_id)
    except (TypeError, ValueError):
        return
    db = get_db()
    delete_local_user_rows(key)
    db.execute("DELETE FROM login_failures WHERE email = (SELECT email FROM users WHERE id = ?)", (key,))
    db.execute("DELETE FROM users WHERE id = ?", (key,))
    db.commit()


# -- one-time email tokens -------------------------------------------------


def _token_hash(token: str) -> str:
    return hashlib.sha256(str(token).encode("utf-8")).hexdigest()


def create_email_token(
    user_id: Any,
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
        (_iso(now), int(user_id), purpose),
    )
    db.execute(
        """
        INSERT INTO email_tokens (
            id, user_id, purpose, token_hash, new_email, expires_at, used_at, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, NULL, ?)
        """,
        (
            uuid.uuid4().hex,
            int(user_id),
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


def delete_email_tokens_for_user(user_id: Any) -> None:
    db = get_db()
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (int(user_id),))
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
