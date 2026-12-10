"""Phase 5: mode switching, upload consent and explicit offline fallback."""

from __future__ import annotations

import io
from pathlib import Path
from typing import ClassVar

import pytest

from adapters import AdapterHealth, AdapterUnavailableError
from app import create_app
from db import get_job
from schemas import DocumentResult
from tests.helpers import csrf_token, pdf_bytes
from tests.phase2_fixtures import make_result


class SuccessfulRemoteStub:
    calls: ClassVar[list[str]] = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    def process(self, file_bytes: bytes, file_name: str, *, job_id: str | None = None):
        type(self).calls.append(job_id or "")
        return make_result(job_id=job_id or "", file_name=file_name)

    def health(self) -> AdapterHealth:
        return AdapterHealth(ok=True, detail="Stub online service is ready.")


class FailingRemoteStub:
    calls: ClassVar[list[str]] = []

    def __init__(self, *args, **kwargs) -> None:
        pass

    def process(self, file_bytes: bytes, file_name: str, *, job_id: str | None = None):
        type(self).calls.append(job_id or "")
        raise AdapterUnavailableError(
            "The online service could not be reached. Your file is still on this computer."
        )

    def health(self) -> AdapterHealth:
        return AdapterHealth(ok=False, detail="Stub online service is unavailable.")


@pytest.fixture()
def online_app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key",
            "DATA_DIR": str(tmp_path / "data"),
            "MAX_UPLOAD_MB": 2,
            "RUN_JOBS_SYNC": True,
            "OCR_BACKEND": "tesseract",
            "TESSERACT_CMD": "",
            "APP_MODE": "offline",
            "REMOTE_SERVICE_URL": "https://service.example.test",
            "REMOTE_SERVICE_TOKEN": "test-token",
            "REMOTE_MAX_UPLOAD_MB": 2,
        }
    )
    SuccessfulRemoteStub.calls = []
    FailingRemoteStub.calls = []
    yield app


@pytest.fixture()
def online_client(online_app):
    return online_app.test_client()


def set_mode(client, mode: str):
    token = csrf_token(client)
    return client.post(
        "/api/settings/mode",
        json={"mode": mode},
        headers={"X-CSRF-Token": token},
    )


def upload(client, filename: str, payload: bytes, *, consent: str | None = None):
    token = csrf_token(client)
    data = {"files": (io.BytesIO(payload), filename)}
    if consent is not None:
        data["consent"] = consent
    return client.post(
        "/api/documents",
        data=data,
        headers={"X-CSRF-Token": token},
        content_type="multipart/form-data",
    )


def test_mode_switch_requires_remote_configuration(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key",
            "DATA_DIR": str(tmp_path / "data"),
            "RUN_JOBS_SYNC": True,
            "APP_MODE": "offline",
            "REMOTE_SERVICE_URL": "",
            "REMOTE_SERVICE_TOKEN": "",
        }
    )
    client = app.test_client()
    response = set_mode(client, "online")
    assert response.status_code == 400
    assert "configure" in response.get_json()["error"].lower()


def test_online_mode_without_remote_configuration_stays_offline(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key",
            "DATA_DIR": str(tmp_path / "data"),
            "RUN_JOBS_SYNC": True,
            "APP_MODE": "online",
            "REMOTE_SERVICE_URL": "",
            "REMOTE_SERVICE_TOKEN": "",
        }
    )
    client = app.test_client()
    html = client.get("/").get_data(as_text=True)
    assert "Offline" in html
    assert "data-online-consent" not in html
    health = client.get("/api/health").get_json()
    assert health["mode"] == "offline"


def test_online_mode_renders_a_consent_notice(online_client):
    assert set_mode(online_client, "online").status_code == 200
    home = online_client.get("/")
    html = home.get_data(as_text=True)
    assert "I consent to this upload" in html
    assert "data-online-consent" in html
    assert "service.example.test" in html

    assert set_mode(online_client, "offline").status_code == 200
    home = online_client.get("/")
    assert "I consent to this upload" not in home.get_data(as_text=True)


def test_online_upload_requires_explicit_consent(
    online_app, online_client, monkeypatch
):
    monkeypatch.setattr(
        "services.runner.RemoteAdapter", SuccessfulRemoteStub
    )
    assert set_mode(online_client, "online").status_code == 200

    response = upload(online_client, "consent.pdf", pdf_bytes(pages=1))
    assert response.status_code == 400
    payload = response.get_json()
    assert payload["consent_required"] is True
    assert "consent" in payload["error"].lower()
    assert SuccessfulRemoteStub.calls == []

    uploads = Path(online_app.config["PATHS"]["uploads"])
    assert [item for item in uploads.iterdir() if item.is_dir()] == []

    response = upload(
        online_client, "consent.pdf", pdf_bytes(pages=1), consent="1"
    )
    assert response.status_code == 201
    job = response.get_json()["jobs"][0]
    assert job["processing_mode"] == "online"
    assert job["status"] == "review"
    assert job["fallback_available"] is False
    assert len(SuccessfulRemoteStub.calls) == 1

    with online_app.app_context():
        stored = get_job(job["id"])
    assert stored is not None
    assert stored["processing_mode"] == "online"
    assert stored["consent_at"]

    result = online_client.get(f"/api/jobs/{job['id']}/result")
    assert result.status_code == 200
    parsed = DocumentResult.model_validate(result.get_json())
    assert parsed.contract_version == "1.0"
    assert parsed.job_id == job["id"]

    pages_dir = Path(online_app.config["PATHS"]["pages"]) / job["id"]
    assert not pages_dir.exists() or not list(pages_dir.glob("*.png"))

    detail = online_client.get(f"/jobs/{job['id']}").get_data(as_text=True)
    assert "Online service" in detail
    assert "No locally stored page images" in detail
    assert 'src="None"' not in detail


def test_online_failure_asks_before_offline_fallback(
    online_app, online_client, monkeypatch
):
    monkeypatch.setattr("services.runner.RemoteAdapter", FailingRemoteStub)
    assert set_mode(online_client, "online").status_code == 200
    FailingRemoteStub.calls = []

    response = upload(
        online_client, "fallback.pdf", pdf_bytes(pages=1), consent="1"
    )
    assert response.status_code == 201
    job_id = response.get_json()["jobs"][0]["id"]

    status = online_client.get(f"/api/jobs/{job_id}").get_json()
    assert status["status"] == "failed"
    assert status["fallback_available"] is True
    assert status["processing_mode"] == "online"
    assert "online service" in status["error"].lower()
    assert len(FailingRemoteStub.calls) == 1

    pages_dir = Path(online_app.config["PATHS"]["pages"]) / job_id
    assert not pages_dir.exists() or not list(pages_dir.glob("*.png"))

    detail = online_client.get(f"/jobs/{job_id}").get_data(as_text=True)
    assert "Offline fallback available" in detail
    assert "Process offline instead" in detail

    # Nothing may be retried automatically. The user must ask for this route.
    assert online_client.get(f"/api/jobs/{job_id}").get_json()["status"] == "failed"
    assert len(FailingRemoteStub.calls) == 1

    token = csrf_token(online_client)
    fallback = online_client.post(
        f"/api/jobs/{job_id}/fallback",
        headers={"X-CSRF-Token": token},
    )
    assert fallback.status_code == 200
    payload = fallback.get_json()
    assert payload["status"] == "review"
    assert payload["processing_mode"] == "offline"
    assert payload["fallback_available"] is False

    assert len(FailingRemoteStub.calls) == 1
    result = online_client.get(f"/api/jobs/{job_id}/result")
    assert result.status_code == 200
    assert DocumentResult.model_validate(result.get_json()).job_id == job_id


def test_fallback_route_rejects_jobs_without_a_pending_fallback(online_client):
    token = csrf_token(online_client)
    response = online_client.post(
        f"/api/jobs/{'a' * 32}/fallback",
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 404
