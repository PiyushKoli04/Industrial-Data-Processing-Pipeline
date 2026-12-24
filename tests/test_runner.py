from __future__ import annotations

import secrets

from adapters import OfflineProcessingOutcome
from db import create_job, get_db, get_job, set_setting
from schemas import DocumentType
from services import runner
from services.results import load_result
from services.runner import process_job
from services.storage import safe_job_dir
from tests.phase2_fixtures import field, make_result


def test_missing_upload_fails_cleanly(app):
    with app.app_context():
        job = create_job("f" * 32, "missing.pdf", "pdf")

    process_job(app, job["id"])

    with app.app_context():
        updated = get_db().execute(
            "SELECT status, error FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone()
    assert updated["status"] == "failed"
    assert "upload is missing" in updated["error"]


def test_corrupt_stored_upload_fails_cleanly(app):
    with app.app_context():
        job = create_job("1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d", "broken.pdf", "pdf")
        upload_dir = safe_job_dir(app.config["PATHS"]["uploads"], job["id"])
        upload_dir.mkdir(parents=True, exist_ok=True)
        (upload_dir / "broken.pdf").write_bytes(b"%PDF-1.4\nnot a PDF")

    process_job(app, job["id"])

    with app.app_context():
        updated = get_db().execute(
            "SELECT status, error FROM jobs WHERE id = ?", (job["id"],)
        ).fetchone()
    assert updated["status"] == "failed"
    assert updated["error"]
    assert "Traceback" not in updated["error"]


def test_process_job_ignores_non_queued_jobs(app):
    with app.app_context():
        row = get_db().execute(
            "SELECT id, status FROM jobs WHERE id = ?", ("a" * 32,)
        ).fetchone()
        assert row["status"] == "review"

    process_job(app, "a" * 32)

    with app.app_context():
        row = get_db().execute(
            "SELECT status FROM jobs WHERE id = ?", ("a" * 32,)
        ).fetchone()
    assert row["status"] == "review"


def _run_fake_processing(
    app,
    monkeypatch,
    *,
    job_id: str,
    doc_confidence: float,
    field_confidences: list[float],
    auto_approve: str | None = None,
    threshold: float | None = None,
    drop_threshold_config: bool = False,
):
    if auto_approve is not None:
        with app.app_context():
            set_setting(get_db(), "auto_approve", auto_approve)
    if threshold is not None:
        app.config["AUTO_APPROVE_THRESHOLD"] = threshold
    if drop_threshold_config:
        app.config.pop("AUTO_APPROVE_THRESHOLD", None)

    with app.app_context():
        create_job(job_id, "invoice.pdf", "pdf")
        upload_dir = safe_job_dir(app.config["PATHS"]["uploads"], job_id)
        upload_dir.mkdir(parents=True, exist_ok=True)
        (upload_dir / "invoice.pdf").write_bytes(b"%PDF-1.4\n")

    result = make_result(job_id=job_id, file_name="invoice.pdf", with_schema=False)
    result.document_type = DocumentType(
        label="invoice", confidence=doc_confidence
    )
    result.pages[0].fields = [
        field(
            f"field_{index}",
            f"Field {index}",
            "value",
            "value",
            "text",
            confidence=confidence,
        )
        for index, confidence in enumerate(field_confidences)
    ]

    def fake_process_offline(_app, _connection, _job_id, _source_path, _job):
        return OfflineProcessingOutcome(
            result=result,
            page_meta=[],
            kind="offline",
            page_count=1,
        )

    monkeypatch.setattr(runner, "_process_offline", fake_process_offline)
    process_job(app, job_id)

    with app.app_context():
        job = get_job(job_id)
        assert job is not None
        stored = load_result(app.config["DATA_DIR"], job)
    return job, stored


def test_auto_approve_is_off_by_default(app, monkeypatch, client):
    settings_response = client.get("/api/settings")
    assert settings_response.status_code == 200
    assert settings_response.get_json() == {"auto_approve": "0"}
    settings_page = client.get("/settings")
    assert "default: OFF" in settings_page.get_data(as_text=True)

    job, stored = _run_fake_processing(
        app,
        monkeypatch,
        job_id=secrets.token_hex(16),
        doc_confidence=0.99,
        field_confidences=[0.99, 0.99],
    )

    assert job["status"] == "review"
    assert job["auto_approved"] == 0
    assert job["review_status"] == "needs_review"
    assert stored is not None
    assert stored.proposed_schema is None


def test_auto_approve_requires_auto_approve_threshold_for_every_field(
    app, monkeypatch
):
    app.config["CLASSIFICATION_CONFIDENCE_THRESHOLD"] = 0.55
    app.config["AUTO_APPROVE_THRESHOLD"] = 0.85
    below_job_id = secrets.token_hex(16)
    below_job, below_result = _run_fake_processing(
        app,
        monkeypatch,
        job_id=below_job_id,
        doc_confidence=0.95,
        field_confidences=[0.84, 0.95],
        auto_approve="1",
    )
    assert below_job["status"] == "review"
    assert below_job["auto_approved"] == 0
    assert below_result is not None
    assert below_result.proposed_schema is None

    above_job_id = secrets.token_hex(16)
    above_job, above_result = _run_fake_processing(
        app,
        monkeypatch,
        job_id=above_job_id,
        doc_confidence=0.95,
        field_confidences=[0.85, 0.95],
        auto_approve="1",
    )
    assert above_job["status"] == "ready"
    assert above_job["auto_approved"] == 1
    assert above_job["review_status"] == "ready"
    assert above_result is not None
    assert above_result.proposed_schema is not None


def test_auto_approve_falls_back_to_default_threshold(app, monkeypatch):
    ready_job, _ = _run_fake_processing(
        app,
        monkeypatch,
        job_id=secrets.token_hex(16),
        doc_confidence=0.90,
        field_confidences=[0.85],
        auto_approve="1",
        drop_threshold_config=True,
    )
    assert ready_job["status"] == "ready"
    assert ready_job["auto_approved"] == 1

    review_job, _ = _run_fake_processing(
        app,
        monkeypatch,
        job_id=secrets.token_hex(16),
        doc_confidence=0.90,
        field_confidences=[0.84],
        auto_approve="1",
    )
    assert review_job["status"] == "review"
    assert review_job["auto_approved"] == 0


def test_auto_approve_never_approves_when_there_are_no_fields(app, monkeypatch):
    job, stored = _run_fake_processing(
        app,
        monkeypatch,
        job_id=secrets.token_hex(16),
        doc_confidence=0.99,
        field_confidences=[],
        auto_approve="1",
        threshold=0.85,
    )

    assert job["status"] == "review"
    assert job["auto_approved"] == 0
    assert stored is not None
    assert stored.proposed_schema is None
