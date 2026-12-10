"""Phase 5: end-to-end offline versus remote comparison on one fixture.

The FastAPI service is started on loopback in a background thread. No external
host is contacted.
"""

from __future__ import annotations

import socket
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from adapters import AdapterAuthError, AdapterSizeError, OfflineAdapter, RemoteAdapter
from remote_service import RemoteSettings, create_remote_app
from schemas import DocumentResult
from tests.helpers import pdf_bytes

TOKEN = "integration-token"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture()
def remote_url(tmp_path):
    port = _free_port()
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
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    deadline = time.monotonic() + 15
    while not server.started:
        if not thread.is_alive():
            raise RuntimeError("The local test service stopped before startup.")
        if time.monotonic() > deadline:
            raise RuntimeError("The local test service did not start in time.")
        time.sleep(0.02)

    try:
        yield f"http://127.0.0.1:{port}", settings
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


def _offline_config() -> dict[str, object]:
    return {
        "MAX_UPLOAD_MB": 2,
        "MAX_PAGES": 10,
        "OCR_BACKEND": "tesseract",
        "OCR_DPI": 300,
        "OCR_LANGUAGE": "eng",
        "LOW_CONFIDENCE_THRESHOLD": 0.75,
        "CLASSIFICATION_CONFIDENCE_THRESHOLD": 0.55,
    }


def test_offline_and_remote_produce_the_same_contract_result(remote_url):
    url, settings = remote_url
    payload = pdf_bytes(pages=2)
    job_id = "compare-0001"
    file_name = "compare_invoice.pdf"

    offline = OfflineAdapter(_offline_config()).process(
        payload, file_name, job_id=job_id
    )
    remote = RemoteAdapter(
        url,
        TOKEN,
        max_upload_bytes=2 * 1024 * 1024,
        timeout=60,
    ).process(payload, file_name, job_id=job_id)

    assert isinstance(offline, DocumentResult)
    assert isinstance(remote, DocumentResult)
    assert DocumentResult.model_validate(offline.model_dump(mode="json"))
    assert DocumentResult.model_validate(remote.model_dump(mode="json"))
    assert remote.contract_version == "1.0"
    assert remote.job_id == job_id
    assert offline.model_dump(mode="json") == remote.model_dump(mode="json")

    store_root = Path(settings.storage_dir)
    assert [entry for entry in store_root.iterdir() if entry.is_dir()] == []


def test_remote_adapter_health_and_token_mapping(remote_url):
    url, _settings = remote_url
    adapter = RemoteAdapter(url, TOKEN, timeout=30, health_timeout=10)
    health = adapter.health()
    assert health.ok is True
    assert health.version

    wrong = RemoteAdapter(url, "wrong-token", timeout=30)
    with pytest.raises(AdapterAuthError):
        wrong.process(pdf_bytes(pages=1), "invoice.pdf", job_id="auth-test-0001")


def test_remote_adapter_maps_a_real_413_to_a_size_error(remote_url):
    url, _settings = remote_url
    adapter = RemoteAdapter(
        url,
        TOKEN,
        max_upload_bytes=2 * 1024 * 1024,
        timeout=30,
    )
    oversized = b"%PDF-1.4\n" + b"x" * (1024 * 1024 + 64)
    with pytest.raises(AdapterSizeError):
        adapter.process(oversized, "oversized.pdf", job_id="size-test-0001")
