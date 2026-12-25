"""Per-user retention helpers.

The global ``RETENTION_HOURS`` remains the baseline. A user may ask to keep
their history longer (``users.retention_days``), capped by
``MAX_USER_RETENTION_DAYS``; it can never shorten the global window.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any


def effective_retention_hours(
    base_hours: float,
    user_retention_days: Any,
    max_user_retention_days: int,
) -> float:
    base = float(base_hours or 0)
    try:
        days = int(user_retention_days) if user_retention_days else 0
    except (TypeError, ValueError):
        days = 0
    if days <= 0:
        return base
    capped = min(days, max(1, int(max_user_retention_days or 0)))
    return max(base, float(capped) * 24.0)


def retention_hours_for_user(app_config: Any, user: dict | None) -> float:
    base = float(app_config.get("RETENTION_HOURS", 24) or 0)
    if not user:
        return base
    return effective_retention_hours(
        base,
        user.get("retention_days"),
        int(app_config.get("MAX_USER_RETENTION_DAYS", 90) or 90),
    )


def expires_at(
    created_at: str | None,
    base_hours: float,
    user_retention_days: Any,
    max_user_retention_days: int,
) -> str | None:
    if not created_at:
        return None
    hours = effective_retention_hours(
        base_hours, user_retention_days, max_user_retention_days
    )
    if hours <= 0:
        return None
    try:
        created = datetime.fromisoformat(str(created_at))
    except (TypeError, ValueError):
        return None
    return (created + timedelta(hours=hours)).isoformat(timespec="seconds")
