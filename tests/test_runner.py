from __future__ import annotations

from pathlib import Path

from db import create_job, get_db
from services.runner import process_job
from services.storage import safe_job_dir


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
