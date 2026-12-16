from __future__ import annotations

from datetime import datetime

from db import create_job, get_db, get_job
from services.cleanup import sweep_expired
from services.storage import safe_job_dir

OLD = "2026-11-29T10:00:00"
RECENT = "2026-12-01T10:00:00"
NOW = datetime(2026, 12, 1, 12, 0, 0)


def _job(app, job_id: str, created_at: str, status: str = "review") -> dict:
    with app.app_context():
        create_job(job_id, "invoice.pdf", "pdf")
        get_db().execute(
            "UPDATE jobs SET created_at = ?, status = ? WHERE id = ?",
            (created_at, status, job_id),
        )
        get_db().commit()
        return get_job(job_id)


def _artifacts(app, job_id: str) -> list:
    paths = app.config["PATHS"]
    upload_dir = safe_job_dir(paths["uploads"], job_id)
    pages_dir = safe_job_dir(paths["pages"], job_id)
    upload_dir.mkdir(parents=True, exist_ok=True)
    pages_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "source.pdf").write_bytes(b"%PDF-1.4\n")
    (pages_dir / "page-001.png").write_bytes(b"png")
    results = paths["results"]
    exports = paths["exports"]
    files = [
        results / f"{job_id}.json",
        results / f"{job_id}.meta.json",
        results / f"{job_id}.suggestion.json",
        exports / f"{job_id}.xlsx",
    ]
    for path in files:
        path.write_bytes(b"data")
    return [upload_dir, pages_dir, *files]


def test_sweep_expires_old_jobs_and_removes_all_artifacts(app, client):
    job_id = "9" * 32
    job = _job(app, job_id, OLD)
    assert job is not None
    artifacts = _artifacts(app, job_id)

    counts = sweep_expired(app, now=NOW)

    assert counts["expired"] == 1
    assert counts["artifacts_removed"] == 6
    assert counts["errors"] == 0
    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["status"] == "expired"
    assert stored["result_path"] is None
    assert stored["fallback_available"] == 0
    assert stored["error"]
    assert not any(path.exists() for path in artifacts)

    page = client.get(f"/jobs/{job_id}")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Files removed" in html
    assert "Upload again" in html


def test_sweep_keeps_recent_jobs_and_files(app):
    job_id = "8" * 32
    job = _job(app, job_id, RECENT)
    assert job is not None
    artifacts = _artifacts(app, job_id)

    sweep_expired(app, now=NOW)

    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["status"] == "review"
    assert all(path.exists() for path in artifacts)


def test_sweep_skips_sample_rows(app):
    job_id = "7" * 32
    _job(app, job_id, OLD)
    with app.app_context():
        get_db().execute("UPDATE jobs SET is_sample = 1 WHERE id = ?", (job_id,))
        get_db().commit()

    sweep_expired(app, now=NOW)

    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["status"] == "review"


def test_zero_retention_disables_cleanup(app):
    job_id = "6" * 32
    _job(app, job_id, OLD)
    artifacts = _artifacts(app, job_id)

    counts = sweep_expired(app, now=NOW, retention_hours=0)

    assert counts == {
        "examined": 0,
        "expired": 0,
        "artifacts_removed": 0,
        "errors": 0,
    }
    assert all(path.exists() for path in artifacts)
    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["status"] == "review"


def test_sweep_does_not_expire_when_artifacts_survive(app, monkeypatch):
    job_id = "2" * 32
    _job(app, job_id, OLD)
    _artifacts(app, job_id)
    monkeypatch.setattr("services.cleanup._remove_tree", lambda _path: False)

    counts = sweep_expired(app, now=NOW)

    assert counts["errors"] == 2
    assert counts["expired"] == 0
    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["status"] == "review"


def test_invalid_job_id_is_reported_without_stopping_the_sweep(app):
    job_id = "bad id"
    _job(app, job_id, OLD)

    counts = sweep_expired(app, now=NOW)

    assert counts["errors"] == 1
    assert counts["expired"] == 0
    with app.app_context():
        stored = get_job(job_id)
    assert stored is not None
    assert stored["status"] == "review"
