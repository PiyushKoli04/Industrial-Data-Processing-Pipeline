"""Processing adapter contract shared by offline and online engines.

Every adapter returns the same versioned :class:`DocumentResult`. The optional
``job_id`` keyword lets the local application keep its job identifier while the
remote service remains stateless. It is not part of the document contract.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol, runtime_checkable

from schemas import DocumentResult


@dataclass(frozen=True)
class AdapterHealth:
    """Result of a lightweight adapter availability check."""

    ok: bool
    detail: str
    version: str | None = None
    latency_ms: int | None = None


class AdapterError(Exception):
    """Base class for adapter failures with a user-safe message.

    ``fallback_allowed`` tells the job runner whether the user may be offered
    an offline fallback. It never triggers an automatic fallback.
    """

    fallback_allowed = True

    def __init__(self, message: str, *, detail: str | None = None) -> None:
        """Initialize the error with a user-safe message and optional detail."""
        super().__init__(message)
        self.detail = detail


class AdapterConfigurationError(AdapterError):
    """The selected adapter is not configured correctly."""


class AdapterValidationError(AdapterError):
    """The document or the returned contract is not valid."""


class AdapterUnavailableError(AdapterError):
    """The remote service could not be reached."""


class AdapterTimeoutError(AdapterUnavailableError):
    """The remote service did not answer within the configured timeout."""


class AdapterAuthError(AdapterError):
    """The remote service rejected the access token."""


class AdapterSizeError(AdapterError):
    """The document is larger than the remote service accepts."""


class AdapterRateLimitError(AdapterError):
    """The remote service asked the client to slow down."""


class AdapterServiceError(AdapterError):
    """The remote service returned a server error."""


class AdapterProcessingError(AdapterError):
    """The local pipeline failed unexpectedly."""

    fallback_allowed = False


@runtime_checkable
class ProcessingAdapter(Protocol):
    """Formal interface for a document processing engine."""

    name: str

    def process(
        self,
        file_bytes: bytes,
        file_name: str,
        *,
        job_id: str | None = None,
    ) -> DocumentResult:
        """Process one document and return a contract-valid result."""

    def health(self) -> AdapterHealth:
        """Return whether the adapter is ready, without processing a document."""
