from __future__ import annotations

from db import get_day_counts, get_job, get_stats, list_jobs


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
