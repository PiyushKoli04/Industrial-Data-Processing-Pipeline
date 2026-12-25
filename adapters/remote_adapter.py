"""HTTP adapter for the FastAPI remote processing service.

The adapter never uploads a document unless the caller asks it to. Consent is
checked by the Flask upload route before a job is created. This module maps
network, authentication, size and contract failures onto a small error
hierarchy so the UI can explain what happened and ask before falling back.
"""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from adapters.base import (
    AdapterAuthError,
    AdapterConfigurationError,
    AdapterHealth,
    AdapterRateLimitError,
    AdapterServiceError,
    AdapterSizeError,
    AdapterTimeoutError,
    AdapterUnavailableError,
    AdapterValidationError,
)
from adapters.offline_adapter import resolve_job_id
from schemas import DocumentResult
from services.storage import InvalidUploadError, validate_upload_metadata

MIME_TYPES = {
    "pdf": "application/pdf",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "png": "image/png",
    "tif": "image/tiff",
    "tiff": "image/tiff",
}

MAX_DETAIL_CHARS = 300


def _clean_detail(value: Any) -> str:
    """Collapse whitespace and truncate a remote error detail string."""
    text = " ".join(str(value or "").split())
    return text[:MAX_DETAIL_CHARS]


def _remote_detail(response: httpx.Response) -> str:
    """Extract a concise, sanitized error detail from a remote JSON response."""
    try:
        payload = response.json()
    except ValueError:
        return ""
    if not isinstance(payload, dict):
        return ""
    detail = payload.get("detail", payload.get("error", payload.get("message")))
    if isinstance(detail, list):
        parts = []
        for item in detail[:3]:
            if isinstance(item, dict):
                parts.append(str(item.get("msg") or item.get("message") or ""))
            else:
                parts.append(str(item))
        return _clean_detail("; ".join(part for part in parts if part))
    return _clean_detail(detail)


def remote_host(base_url: str) -> str:
    """Return a display-safe host for the configured service URL."""
    parts = urlsplit(str(base_url or "").strip())
    return parts.netloc or str(base_url or "").strip()


def remote_configured(base_url: str, token: str) -> tuple[bool, str]:
    """Validate the remote service URL and token, returning (ok, reason)."""
    url = str(base_url or "").strip()
    secret = str(token or "").strip()
    if not url:
        return False, "The service URL is not set."
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        return False, "The service URL must be a complete http(s) URL."
    if parts.username or parts.password:
        return False, "The service URL must not contain embedded credentials."
    if parts.query or parts.fragment:
        return False, "The service URL must not contain a query or fragment."
    if not secret:
        return False, "The service token is not set."
    return True, "The connected service is configured."


class RemoteAdapter:
    """Send one document to the authenticated FastAPI service."""

    name = "online"

    def __init__(
        self,
        base_url: str,
        token: str,
        *,
        timeout: float = 120.0,
        connect_timeout: float = 5.0,
        health_timeout: float = 5.0,
        max_upload_bytes: int = 50 * 1024 * 1024,
        verify: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Validate settings and configure the HTTP remote processing adapter."""
        configured, reason = remote_configured(base_url, token)
        if not configured:
            raise AdapterConfigurationError(reason)
        if max_upload_bytes <= 0:
            raise AdapterConfigurationError(
                "The service upload size limit must be greater than zero."
            )

        self.base_url = base_url.rstrip("/")
        self._token = str(token).strip()
        self.timeout = max(1.0, float(timeout))
        self.connect_timeout = max(0.5, float(connect_timeout))
        self.health_timeout = max(0.5, float(health_timeout))
        self.max_upload_bytes = int(max_upload_bytes)
        self.verify = bool(verify)
        self._transport = transport

    # -- ProcessingAdapter -------------------------------------------------
    def process(
        self,
        file_bytes: bytes,
        file_name: str,
        *,
        job_id: str | None = None,
    ) -> DocumentResult:
        """Upload a document to the remote service and validate its DocumentResult."""
        if not isinstance(file_bytes, (bytes, bytearray)) or not file_bytes:
            raise AdapterValidationError("The uploaded file is empty.")

        resolved_job_id = resolve_job_id(job_id)
        try:
            safe_name, extension = validate_upload_metadata(
                file_name,
                len(file_bytes),
                self.max_upload_bytes,
            )
        except InvalidUploadError as exc:
            message = str(exc)
            if "size limit" in message.lower():
                raise AdapterSizeError(
                    "The document is larger than the connected service allows."
                ) from exc
            raise AdapterValidationError(message) from exc

        headers = {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/json",
            "User-Agent": "DocuSheet/0.6",
        }
        data = {"job_id": resolved_job_id}
        files = {
            "file": (
                safe_name,
                bytes(file_bytes),
                MIME_TYPES.get(extension, "application/octet-stream"),
            )
        }

        try:
            with self._client(self.timeout) as client:
                response = client.post(
                    f"{self.base_url}/v1/process",
                    headers=headers,
                    data=data,
                    files=files,
                )
        except httpx.TimeoutException as exc:
            raise AdapterTimeoutError(
                "The connected service did not answer in time. Your file is still "
                "stored here."
            ) from exc
        except httpx.RequestError as exc:
            raise AdapterUnavailableError(
                "The connected service could not be reached. Your file is still "
                "stored here."
            ) from exc

        self._raise_for_status(response)
        try:
            payload = response.json()
        except ValueError as exc:
            raise AdapterValidationError(
                "The connected service returned an invalid response."
            ) from exc
        try:
            result = DocumentResult.model_validate(payload)
        except ValidationError as exc:
            raise AdapterValidationError(
                "The connected service returned a result that does not match the "
                "DocumentResult contract.",
                detail=str(exc),
            ) from exc

        if result.job_id != resolved_job_id:
            raise AdapterValidationError(
                "The connected service returned a result for a different job."
            )
        return result

    def health(self) -> AdapterHealth:
        """Check remote service reachability, auth, and latency."""
        started = time.monotonic()
        try:
            with self._client(self.health_timeout) as client:
                response = client.get(
                    f"{self.base_url}/v1/health",
                    headers={
                        "Authorization": f"Bearer {self._token}",
                        "Accept": "application/json",
                    },
                )
        except httpx.TimeoutException:
            return AdapterHealth(
                ok=False,
                detail="The connected service health check timed out.",
                latency_ms=self._elapsed_ms(started),
            )
        except httpx.RequestError:
            return AdapterHealth(
                ok=False,
                detail="The connected service could not be reached.",
                latency_ms=self._elapsed_ms(started),
            )

        latency = self._elapsed_ms(started)
        if response.status_code in {401, 403}:
            return AdapterHealth(
                ok=False,
                detail="The connected service rejected the access token.",
                latency_ms=latency,
            )
        if response.status_code != 200:
            return AdapterHealth(
                ok=False,
                detail=f"The connected service health check returned HTTP {response.status_code}.",
                latency_ms=latency,
            )
        try:
            payload = response.json()
        except ValueError:
            payload = {}
        version = str(payload.get("version") or "") or None
        retention = payload.get("retention_hours")
        detail = "Connected service is ready."
        if retention is not None:
            detail += f" Service retention: {retention} hour(s)."
        return AdapterHealth(ok=True, detail=detail, version=version, latency_ms=latency)

    # -- Internals ---------------------------------------------------------
    def _client(self, timeout: float) -> httpx.Client:
        """Create an httpx client configured with timeouts and TLS verification."""
        return httpx.Client(
            timeout=httpx.Timeout(timeout, connect=self.connect_timeout),
            verify=self.verify,
            follow_redirects=False,
            transport=self._transport,
        )

    @staticmethod
    def _elapsed_ms(started: float) -> int:
        """Return elapsed time in whole milliseconds since ``started``."""
        return max(0, round((time.monotonic() - started) * 1000))

    @staticmethod
    def _raise_for_status(response: httpx.Response) -> None:
        """Map non-2xx remote HTTP responses to adapter error subclasses."""
        status = response.status_code
        if 200 <= status < 300:
            return
        detail = _remote_detail(response)
        suffix = f" {detail}" if detail else ""

        if status in {401, 403}:
            raise AdapterAuthError(
                "The connected service rejected the access token.",
                detail=detail or None,
            )
        if status == 413:
            raise AdapterSizeError(
                "The connected service rejected the document size." + suffix,
                detail=detail or None,
            )
        if status in {400, 415, 422}:
            raise AdapterValidationError(
                "The connected service rejected the document."
                + (f" {detail}" if detail else ""),
                detail=detail or None,
            )
        if status == 429:
            raise AdapterRateLimitError(
                "The connected service is busy. Try again shortly.",
                detail=detail or None,
            )
        if 500 <= status < 600:
            raise AdapterServiceError(
                "The connected service could not process the document.",
                detail=detail or None,
            )
        raise AdapterServiceError(
            f"The connected service returned HTTP {status}.",
            detail=detail or None,
        )
