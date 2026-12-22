from __future__ import annotations

from db import create_job, get_job, update_job
from services.storage import safe_job_dir
from tests.helpers import csrf_token, pdf_bytes


def _failed_job(app, job_id: str, *, stored: bool = True, mode: str = "offline"):
    with app.app_context():
        create_job(
            job_id,
            "Display Name.pdf",
            "pdf",
            stored_name="source.pdf",
            processing_mode=mode,
        )
        update_job(job_id, status="failed", error="Temporary failure.")
        if stored:
            upload_dir = safe_job_dir(
                app.config["PATHS"]["uploads"], job_id
            )
            upload_dir.mkdir(parents=True, exist_ok=True)
            (upload_dir / "source.pdf").write_bytes(pdf_bytes(pages=1))
        return get_job(job_id)


def test_retry_reprocesses_a_failed_job_from_the_stored_name(app, client):
    job_id = "1" * 32
    _failed_job(app, job_id)

    response = client.post(
        f"/api/jobs/{job_id}/retry",
        headers={"X-CSRF-Token": csrf_token(client)},
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["status"] in ("review", "ready")
    assert payload["result_ready"] is True
    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["status"] in ("review", "ready")
    assert stored["error"] is None


def test_retry_requires_a_failed_job(client):
    response = client.post(
        f"/api/jobs/{'a' * 32}/retry",
        headers={"X-CSRF-Token": csrf_token(client)},
    )
    assert response.status_code == 409
    assert "Only failed jobs" in response.get_json()["error"]


def test_retry_rejects_a_missing_stored_upload(app, client):
    job_id = "2" * 32
    _failed_job(app, job_id, stored=False)

    response = client.post(
        f"/api/jobs/{job_id}/retry",
        headers={"X-CSRF-Token": csrf_token(client)},
    )

    assert response.status_code == 409
    assert "no longer available" in response.get_json()["error"]


def test_retry_keeps_the_existing_processing_mode(app, client, monkeypatch):
    job_id = "3" * 32
    _failed_job(app, job_id, mode="online")
    calls: list[str] = []
    monkeypatch.setattr(
        "routes.api.enqueue_job", lambda _app, queued_id: calls.append(queued_id)
    )

    response = client.post(
        f"/api/jobs/{job_id}/retry",
        headers={"X-CSRF-Token": csrf_token(client)},
    )

    assert response.status_code == 200
    assert response.get_json()["status"] == "queued"
    assert calls == [job_id]
    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["processing_mode"] == "online"


def test_failed_job_page_offers_retry_and_fallback(app, client):
    job_id = "6" * 32
    _failed_job(app, job_id)
    with app.app_context():
        update_job(job_id, fallback_available=1, error="Service unavailable.")

    response = client.get(f"/jobs/{job_id}")

    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f'data-retry-job="{job_id}"' in html
    assert f'data-fallback-job="{job_id}"' in html
