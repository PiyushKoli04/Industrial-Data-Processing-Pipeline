"""Phase 5: processing adapter contract and remote error mapping."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from adapters import (
    AdapterAuthError,
    AdapterConfigurationError,
    AdapterRateLimitError,
    AdapterServiceError,
    AdapterSizeError,
    AdapterTimeoutError,
    AdapterUnavailableError,
    AdapterValidationError,
    OfflineAdapter,
    RemoteAdapter,
    build_adapter,
)
from schemas import DocumentResult
from tests.phase2_fixtures import make_result

JOB_ID = "adapter-test-0001"


def _adapter(handler, **kwargs: Any) -> RemoteAdapter:
    return RemoteAdapter(
        "https://service.example.test",
        "test-token",
        transport=httpx.MockTransport(handler),
        **kwargs,
    )


def test_build_adapter_uses_offline_by_default():
    adapter = build_adapter({"APP_MODE": "offline"})
    assert isinstance(adapter, OfflineAdapter)
    assert adapter.name == "offline"


def test_build_adapter_rejects_unknown_mode():
    with pytest.raises(AdapterConfigurationError):
        build_adapter({"APP_MODE": "cloud"})


def test_build_adapter_requires_remote_secret():
    with pytest.raises(AdapterConfigurationError):
        build_adapter({"APP_MODE": "online", "REMOTE_SERVICE_URL": "https://x.test"})


def test_build_adapter_passes_tls_verification_to_the_remote_client():
    adapter = build_adapter(
        {
            "APP_MODE": "online",
            "REMOTE_SERVICE_URL": "https://service.example.test",
            "REMOTE_SERVICE_TOKEN": "test-token",
            "REMOTE_VERIFY_TLS": False,
        }
    )
    assert isinstance(adapter, RemoteAdapter)
    assert adapter.verify is False


@pytest.mark.parametrize(
    "url",
    [
        "https://user:secret@service.example.test",
        "https://service.example.test?token=leak",
        "https://service.example.test#fragment",
    ],
)
def test_remote_configuration_rejects_unsafe_url_parts(url: str):
    with pytest.raises(AdapterConfigurationError):
        RemoteAdapter(url, "test-token")


def test_remote_result_must_match_the_contract():
    expected = make_result(job_id=JOB_ID, file_name="invoice.pdf")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=expected.model_dump(mode="json"))

    result = _adapter(handler).process(b"pdf", "invoice.pdf", job_id=JOB_ID)
    assert isinstance(result, DocumentResult)
    assert result.contract_version == "1.0"
    assert result.job_id == JOB_ID


def test_remote_contract_mismatch_is_rejected():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"job_id": JOB_ID, "pages": "not-a-list"})

    with pytest.raises(AdapterValidationError):
        _adapter(handler).process(b"pdf", "invoice.pdf", job_id=JOB_ID)


def test_remote_job_id_mismatch_is_rejected():
    expected = make_result(job_id="different-job-id", file_name="invoice.pdf")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=expected.model_dump(mode="json"))

    with pytest.raises(AdapterValidationError):
        _adapter(handler).process(b"pdf", "invoice.pdf", job_id=JOB_ID)


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, AdapterAuthError),
        (403, AdapterAuthError),
        (413, AdapterSizeError),
        (415, AdapterValidationError),
        (422, AdapterValidationError),
        (429, AdapterRateLimitError),
        (500, AdapterServiceError),
        (503, AdapterServiceError),
    ],
)
def test_remote_http_errors_are_mapped(status: int, error: type[Exception]):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"detail": "remote detail"})

    with pytest.raises(error):
        _adapter(handler).process(b"pdf", "invoice.pdf", job_id=JOB_ID)


def test_remote_timeout_is_mapped():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("timed out", request=request)

    with pytest.raises(AdapterTimeoutError):
        _adapter(handler).process(b"pdf", "invoice.pdf", job_id=JOB_ID)


def test_remote_network_failure_is_mapped():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("unreachable", request=request)

    with pytest.raises(AdapterUnavailableError):
        _adapter(handler).process(b"pdf", "invoice.pdf", job_id=JOB_ID)


def test_remote_client_side_size_limit_is_mapped():
    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("no request should be sent")

    adapter = _adapter(handler, max_upload_bytes=10)
    with pytest.raises(AdapterSizeError):
        adapter.process(b"01234567890", "invoice.pdf", job_id=JOB_ID)


def test_remote_health_reports_version_and_retention():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v1/health"
        return httpx.Response(
            200,
            json={
                "status": "ok",
                "version": "0.6.0",
                "retention_hours": 0,
            },
        )

    health = _adapter(handler).health()
    assert health.ok is True
    assert health.version == "0.6.0"
    assert "retention" in health.detail.lower()
    assert health.latency_ms is not None


def test_remote_health_reports_auth_failure():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"detail": "Invalid access token."})

    health = _adapter(handler).health()
    assert health.ok is False
    assert "token" in health.detail.lower()
