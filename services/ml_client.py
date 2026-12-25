"""HTTP client for the standalone ML analysis service.

The Flask app never imports torch or loads a model in-process. On-demand
analysis calls ``POST {ML_SERVICE_URL}/v1/analyze`` and validates the response
against the ``DocumentAnalysis`` schema before it is returned or persisted.
"""

from __future__ import annotations

import logging

import httpx
from pydantic import ValidationError

from ml.schemas import DocumentAnalysis
from schemas import DocumentResult

logger = logging.getLogger(__name__)


class MLAnalysisClientError(Exception):
    """The ML service is not configured, unreachable, or returned bad data."""


def analyze_result(
    result: DocumentResult,
    *,
    service_url: str,
    token: str = "",
    timeout: int = 120,
) -> DocumentAnalysis:
    """Send an OCR result to the ML analysis service and validate the returned DocumentAnalysis."""
    base_url = (service_url or "").strip().rstrip("/")
    if not base_url:
        raise MLAnalysisClientError(
            "The ML service URL is not configured (ML_SERVICE_URL)."
        )

    headers = {"Accept": "application/json"}
    if token.strip():
        headers["Authorization"] = f"Bearer {token.strip()}"

    try:
        with httpx.Client(timeout=timeout) as client:
            response = client.post(
                f"{base_url}/v1/analyze",
                json=result.model_dump(mode="json"),
                headers=headers,
            )
    except httpx.TimeoutException as exc:
        raise MLAnalysisClientError(
            "The ML service timed out while analyzing the document."
        ) from exc
    except httpx.HTTPError as exc:
        raise MLAnalysisClientError(
            "The ML service could not be reached."
        ) from exc

    if response.status_code == 413:
        raise MLAnalysisClientError("The document is too large for the ML service.")
    if response.status_code == 422:
        detail = _error_detail(response)
        raise MLAnalysisClientError(
            detail or "The ML service rejected the OCR result."
        )
    if response.status_code == 401:
        raise MLAnalysisClientError(
            "The ML service rejected the configured access token."
        )
    if response.status_code >= 400:
        logger.warning(
            "ML service returned HTTP %d for job %s.",
            response.status_code,
            result.job_id,
        )
        raise MLAnalysisClientError("The ML service failed to analyze the document.")

    try:
        return DocumentAnalysis.model_validate(response.json())
    except (ValueError, ValidationError) as exc:
        logger.warning(
            "ML service returned an invalid analysis payload for job %s (%s).",
            result.job_id,
            type(exc).__name__,
        )
        raise MLAnalysisClientError(
            "The ML service returned an invalid analysis response."
        ) from exc


def _error_detail(response: httpx.Response) -> str | None:
    """Extract a truncated error detail string from an HTTP JSON response, if present."""
    try:
        payload = response.json()
    except ValueError:
        return None
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, str) and detail.strip():
        return detail.strip()[:300]
    return None
