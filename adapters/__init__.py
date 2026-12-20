"""Processing adapters: offline by default, online when connected mode is active."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .base import (
    AdapterAuthError,
    AdapterConfigurationError,
    AdapterError,
    AdapterHealth,
    AdapterProcessingError,
    AdapterRateLimitError,
    AdapterServiceError,
    AdapterSizeError,
    AdapterTimeoutError,
    AdapterUnavailableError,
    AdapterValidationError,
    ProcessingAdapter,
)
from .offline_adapter import OfflineAdapter, OfflineProcessingOutcome
from .remote_adapter import RemoteAdapter, remote_configured, remote_host

VALID_MODES = {"offline", "online"}


def build_adapter(
    config: Mapping[str, Any],
    mode: str | None = None,
) -> ProcessingAdapter:
    """Build the adapter selected by the persisted or configured mode."""
    selected = str(
        mode
        or config.get("PROCESSING_MODE")
        or config.get("APP_MODE")
        or "offline"
    ).strip().lower()
    if selected not in VALID_MODES:
        raise AdapterConfigurationError(
            f"Unknown processing mode '{selected}'. Use Standard or Connected."
        )
    if selected == "offline":
        return OfflineAdapter(config)

    max_upload_mb = int(
        config.get("REMOTE_MAX_UPLOAD_MB", config.get("MAX_UPLOAD_MB", 50))
    )
    return RemoteAdapter(
        base_url=str(config.get("REMOTE_SERVICE_URL") or ""),
        token=str(config.get("REMOTE_SERVICE_TOKEN") or ""),
        timeout=float(config.get("REMOTE_TIMEOUT", 120)),
        connect_timeout=float(config.get("REMOTE_CONNECT_TIMEOUT", 5)),
        health_timeout=float(config.get("REMOTE_HEALTH_TIMEOUT", 5)),
        max_upload_bytes=max_upload_mb * 1024 * 1024,
        verify=bool(config.get("REMOTE_VERIFY_TLS", True)),
    )


__all__ = [
    "VALID_MODES",
    "AdapterAuthError",
    "AdapterConfigurationError",
    "AdapterError",
    "AdapterHealth",
    "AdapterProcessingError",
    "AdapterRateLimitError",
    "AdapterServiceError",
    "AdapterSizeError",
    "AdapterTimeoutError",
    "AdapterUnavailableError",
    "AdapterValidationError",
    "OfflineAdapter",
    "OfflineProcessingOutcome",
    "ProcessingAdapter",
    "RemoteAdapter",
    "build_adapter",
    "remote_configured",
    "remote_host",
]
