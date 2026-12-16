from __future__ import annotations

from datetime import datetime
from pathlib import Path

from scripts.benchmark_fixtures import build_report
from scripts.make_fixtures import build_fixtures


def test_report_summarises_passes_failures_and_timings():
    report = build_report(
        [
            {"name": "a.png", "status": "ok", "seconds": 1.25},
            {"name": "b.png", "status": "failed", "seconds": 2.75},
            {"name": "c.png", "status": "warning", "seconds": 0.5},
        ],
        "TesseractEngine",
        generated_at=datetime(2026, 12, 16, 12, 0, 0),
    )

    assert report["generated_at"] == "2026-12-16T12:00:00"
    assert report["fixture_count"] == 3
    assert report["passed"] == 2
    assert report["failed"] == 1
    assert report["total_seconds"] == 4.5
    assert report["average_seconds"] == 1.5
    assert report["slowest"] == {"name": "b.png", "seconds": 2.75}
    assert "not verified" in str(report["ground_truth"]).lower()


def test_fixture_generator_covers_the_hardening_matrix(tmp_path):
    fixtures = build_fixtures(tmp_path)
    names = {Path(item["path"]).name for item in fixtures}

    assert len(names) == 20
    assert {
        "blurred_receipt.png",
        "low_light_form.png",
        "handwritten_note.png",
        "multi_page_form.pdf",
        "dense_table.png",
        "template_invoice_a.png",
        "template_invoice_b.png",
    } <= names
    for item in fixtures:
        assert Path(item["path"]).is_file()
