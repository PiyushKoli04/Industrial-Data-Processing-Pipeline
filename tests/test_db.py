from __future__ import annotations

import sqlite3

import pytest

from db import (
    _migrate_jobs,
    connect_db,
    create_job,
    get_day_counts,
    get_job,
    get_stats,
    list_jobs,
)


def test_list_all_jobs(app):
    with app.app_context():
        jobs = list_jobs()
        assert len(jobs) == 5
        assert jobs[0]["file_name"] == "invoice_1042.pdf"


def test_search_filter(app):
    with app.app_context():
        jobs = list_jobs(search="invoice")
        assert {job["file_name"] for job in jobs} == {"invoice_1042.pdf", "old_invoice.pdf"}
        assert list_jobs(search="missing") == []


def test_date_filter(app):
    with app.app_context():
        jobs = list_jobs(date_str="2026-12-03")
        assert len(jobs) == 1
        assert jobs[0]["status"] == "exported"


def test_like_wildcards_are_treated_literally(app):
    with app.app_context():
        assert list_jobs(search="%") == []
        underscore_matches = list_jobs(search="_")
        assert len(underscore_matches) == 4
        assert all("_" in job["file_name"] for job in underscore_matches)


def test_get_job(app):
    with app.app_context():
        job = get_job("a" * 32)
        assert job is not None
        assert job["status"] == "review"
        assert get_job("missing") is None


def test_day_counts(app):
    with app.app_context():
        counts = get_day_counts("2026-12-01", "2026-12-04")
        assert counts == {
            "2026-12-01": 1,
            "2026-12-02": 1,
            "2026-12-03": 1,
            "2026-12-04": 1,
        }


def test_stats(app):
    with app.app_context():
        stats = get_stats()
        assert stats["total"] == 5
        assert stats["pages"] == 7
        assert stats["status_counts"]["review"] == 1
        assert stats["status_counts"]["exported"] == 1
        assert stats["status_counts"]["failed"] == 1
        assert stats["templates"] == 0
        assert 0.8 < stats["avg_confidence"] < 0.9


def test_migration_adds_stored_name_to_an_older_jobs_table(tmp_path):
    connection = connect_db(tmp_path)
    try:
        connection.execute(
            "CREATE TABLE jobs (id TEXT PRIMARY KEY, file_name TEXT NOT NULL)"
        )
        connection.execute(
            "INSERT INTO jobs (id, file_name) VALUES (?, ?)",
            ("legacy-job", "legacy.pdf"),
        )
        _migrate_jobs(connection)
        columns = {
            row["name"]
            for row in connection.execute("PRAGMA table_info(jobs)").fetchall()
        }
        assert "stored_name" in columns
        row = connection.execute(
            "SELECT stored_name FROM jobs WHERE id = ?", ("legacy-job",)
        ).fetchone()
        assert row["stored_name"] is None
    finally:
        connection.close()


def test_migration_rebuilds_legacy_jobs_check_constraint(tmp_path):
    connection = connect_db(tmp_path)
    try:
        connection.execute(
            """
            CREATE TABLE jobs (
                id TEXT PRIMARY KEY,
                file_name TEXT NOT NULL,
                stored_name TEXT,
                file_ext TEXT NOT NULL DEFAULT '',
                status TEXT NOT NULL DEFAULT 'queued'
                    CHECK (status IN (
                        'queued', 'processing', 'review', 'exported', 'failed', 'expired'
                    )),
                progress INTEGER NOT NULL DEFAULT 0,
                pages INTEGER NOT NULL DEFAULT 0,
                confidence REAL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                result_path TEXT,
                error TEXT,
                is_sample INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        connection.execute(
            "CREATE INDEX idx_jobs_created_at ON jobs (created_at DESC)"
        )
        connection.execute("CREATE INDEX idx_jobs_status ON jobs (status)")
        connection.execute(
            """
            INSERT INTO jobs (
                id, file_name, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?)
            """,
            (
                "legacy-job",
                "legacy.pdf",
                "review",
                "2026-01-01T10:00:00",
                "2026-01-01T10:00:00",
            ),
        )
        connection.commit()

        _migrate_jobs(connection)
        connection.commit()

        table_sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jobs'"
        ).fetchone()["sql"]
        assert "'ready'" in table_sql.lower()
        row = connection.execute(
            "SELECT * FROM jobs WHERE id = ?", ("legacy-job",)
        ).fetchone()
        assert row["file_name"] == "legacy.pdf"
        assert row["stored_name"] is None
        assert row["version"] == 1
        assert row["auto_approved"] == 0
        indexes = {
            index["name"]
            for index in connection.execute("PRAGMA index_list(jobs)").fetchall()
        }
        assert {"idx_jobs_created_at", "idx_jobs_status"} <= indexes

        connection.execute(
            "UPDATE jobs SET status = 'ready' WHERE id = ?", ("legacy-job",)
        )
        connection.commit()
        assert (
            connection.execute(
                "SELECT status FROM jobs WHERE id = ?", ("legacy-job",)
            ).fetchone()["status"]
            == "ready"
        )

        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "UPDATE jobs SET status = 'not-a-status' WHERE id = ?",
                ("legacy-job",),
            )
        connection.rollback()

        # Re-running the migration is a no-op and keeps the preserved row.
        _migrate_jobs(connection)
        connection.commit()
        assert (
            connection.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 1
        )
        assert (
            connection.execute(
                "SELECT status FROM jobs WHERE id = ?", ("legacy-job",)
            ).fetchone()["status"]
            == "ready"
        )
    finally:
        connection.close()


def test_create_job_defaults_stored_name_to_the_display_name(app):
    with app.app_context():
        job = create_job("5" * 32, "invoice.pdf", "pdf")
        assert job["stored_name"] == "invoice.pdf"
        stored = create_job(
            "4" * 32,
            "invoice.pdf",
            "pdf",
            stored_name="source.pdf",
        )
        assert stored["stored_name"] == "source.pdf"
