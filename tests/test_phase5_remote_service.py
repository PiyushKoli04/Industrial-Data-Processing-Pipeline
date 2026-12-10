"""Phase 5: FastAPI remote service auth, limits and retention."""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from remote_service import RemoteSettings, RemoteStore, create_remote_app
from schemas import DocumentResult
from tests.helpers import pdf_bytes

TOKEN = "phase5-test-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def remote_service(tmp_path):
    settings = RemoteSettings(
        service_token=TOKEN,
        max_upload_mb=1,
        max_pages=10,
        retention_hours=0,
        storage_dir=tmp_path / "remote-store",
        ocr_backend="tesseract",
        ocr_dpi=300,
    )
    app = create_remote_app(settings)
    with TestClient(app) as client:
        yield client, settings


def test_remote_service_refuses_to_start_without_a_token(tmp_path):
    settings = RemoteSettings(
        service_token="",
        storage_dir=tmp_path / "remote-store",
    )
    with pytest.raises(RuntimeError, match="TOKEN"):
        create_remote_app(settings)


def test_remote_health_requires_the_bearer_token(remote_service):
    client, _settings = remote_service
    assert client.get("/v1/health").status_code == 401
    assert (
        client.get(
            "/v1/health",
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )

    response = client.get("/v1/health", headers=AUTH)
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["contract_version"] == "1.0"
    assert payload["retention_hours"] == 0


def test_remote_process_rejects_missing_and_wrong_tokens(remote_service):
    client, _settings = remote_service
    files = {"file": ("invoice.pdf", pdf_bytes(pages=1), "application/pdf")}
    assert client.post("/v1/process", files=files).status_code == 401
    assert (
        client.post(
            "/v1/process",
            files=files,
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )


def test_remote_process_returns_the_shared_contract_and_deletes_the_upload(
    remote_service,
):
    client, settings = remote_service
    response = client.post(
        "/v1/process",
        files={"file": ("invoice.pdf", pdf_bytes(pages=1), "application/pdf")},
        data={"job_id": "remote-test-0001"},
        headers=AUTH,
    )
    assert response.status_code == 200
    payload = response.json()
    result = DocumentResult.model_validate(payload)
    assert result.contract_version == "1.0"
    assert result.job_id == "remote-test-0001"
    assert len(result.pages) == 1
    assert response.headers["X-Contract-Version"] == "1.0"

    store_root = Path(settings.storage_dir)
    assert [entry for entry in store_root.iterdir() if entry.is_dir()] == []


def test_remote_process_rejects_invalid_job_ids(remote_service):
    client, _settings = remote_service
    response = client.post(
        "/v1/process",
        files={"file": ("invoice.pdf", pdf_bytes(pages=1), "application/pdf")},
        data={"job_id": "../escape"},
        headers=AUTH,
    )
    assert response.status_code == 422


def test_remote_process_rejects_oversized_uploads(remote_service):
    client, _settings = remote_service
    oversized = b"%PDF-1.4\n" + b"x" * (1024 * 1024 + 32)
    response = client.post(
        "/v1/process",
        files={"file": ("big.pdf", oversized, "application/pdf")},
        headers=AUTH,
    )
    assert response.status_code == 413
    assert "limit" in response.json()["detail"].lower()


def test_remote_process_rejects_unsupported_extensions(remote_service):
    client, _settings = remote_service
    response = client.post(
        "/v1/process",
        files={"file": ("script.exe", b"not a document", "application/octet-stream")},
        headers=AUTH,
    )
    assert response.status_code == 415


def test_remote_process_rejects_too_many_pages(remote_service):
    client, _settings = remote_service
    response = client.post(
        "/v1/process",
        files={"file": ("long.pdf", pdf_bytes(pages=11), "application/pdf")},
        headers=AUTH,
    )
    assert response.status_code == 422
    assert "page" in response.json()["detail"].lower()


def test_remote_processing_does_not_log_the_document_name(
    remote_service, caplog
):
    client, _settings = remote_service
    response = client.post(
        "/v1/process",
        files={
            "file": (
                "private-customer-name.pdf",
                b"%PDF-1.4 not really a pdf",
                "application/pdf",
            )
        },
        headers=AUTH,
    )
    assert response.status_code == 422
    assert "private-customer-name" not in caplog.text


def test_remote_store_removes_expired_uploads(tmp_path):
    root = tmp_path / "retained"
    store = RemoteStore(root, retention_hours=0)
    expired = root / "old-request"
    expired.mkdir()
    old = time.time() - 120
    os.utime(expired, (old, old))

    assert store.cleanup_expired() == 1
    assert not expired.exists()


def test_remote_store_honours_a_positive_retention_window(tmp_path):
    root = tmp_path / "retained"
    store = RemoteStore(root, retention_hours=24)
    recent = root / "recent-request"
    recent.mkdir()
    old = time.time() - 3600
    os.utime(recent, (old, old))

    assert store.cleanup_expired() == 0
    assert recent.exists()


def test_remote_store_removes_one_request_immediately(tmp_path):
    root = tmp_path / "retained"
    store = RemoteStore(root, retention_hours=24)
    request_id, request_dir = store.new_request()
    (request_dir / "upload.pdf").write_bytes(b"data")
    store.remove(request_id)
    assert not request_dir.exists()
