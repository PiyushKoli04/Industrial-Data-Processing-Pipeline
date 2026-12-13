"""Persisted processing-mode helpers.

The mode switch is stored in SQLite so it survives restarts. ``APP_MODE`` is
only the default when no choice has been saved. Online mode is allowed only
when a remote URL and token are configured; the upload route additionally
requires per-upload consent.
"""

from __future__ import annotations

from flask import current_app

from adapters import VALID_MODES, remote_configured, remote_host
from db import get_db, get_setting, set_setting

MODE_SETTING_KEY = "processing_mode"


def env_processing_mode() -> str:
    value = str(current_app.config.get("APP_MODE") or "offline").strip().lower()
    return value if value in VALID_MODES else "offline"


def current_processing_mode() -> str:
    try:
        stored = get_setting(get_db(), MODE_SETTING_KEY)
    except Exception:  # noqa: BLE001 - database checks own their errors
        stored = None
    candidate = str(stored or env_processing_mode()).strip().lower()
    if candidate not in VALID_MODES:
        return "offline"
    if candidate == "online":
        configured, _reason = remote_configured(
            str(current_app.config.get("REMOTE_SERVICE_URL") or ""),
            str(current_app.config.get("REMOTE_SERVICE_TOKEN") or ""),
        )
        # Never present online mode as active when there is no usable service.
        # A previously saved choice becomes active again once configuration is
        # restored, but an unconfigured install always starts offline.
        if not configured:
            return "offline"
    return candidate


def save_processing_mode(mode: str) -> None:
    selected = str(mode or "").strip().lower()
    if selected not in VALID_MODES:
        raise ValueError("Processing mode must be Standard or Connected.")
    set_setting(get_db(), MODE_SETTING_KEY, selected)


def remote_configuration() -> dict[str, object]:
    """Return non-secret remote settings for the UI and health checks."""
    url = str(current_app.config.get("REMOTE_SERVICE_URL") or "").strip()
    token = str(current_app.config.get("REMOTE_SERVICE_TOKEN") or "").strip()
    configured, reason = remote_configured(url, token)
    return {
        "configured": configured,
        "reason": reason,
        "host": remote_host(url),
        "max_upload_mb": int(current_app.config.get("REMOTE_MAX_UPLOAD_MB") or 0),
        "retention_hours": float(
            current_app.config.get("REMOTE_RETENTION_HOURS") or 0
        ),
        "timeout": int(current_app.config.get("REMOTE_TIMEOUT") or 0),
    }


def remote_is_configured() -> bool:
    return bool(remote_configuration()["configured"])
