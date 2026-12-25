from __future__ import annotations

import sys
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import create_app  # noqa: E402
from db import get_db  # noqa: E402


def stamp(days_ago: int, hour: int, minute: int) -> str:
    """Build an ISO-8601 timestamp relative to today for sample job rows."""
    day = date.today() - timedelta(days=days_ago)
    return datetime(day.year, day.month, day.day, hour, minute).isoformat(timespec="seconds")


SAMPLES = [
    {
        "file_name": "invoice_1042_bluepeak.pdf",
        "file_ext": "pdf",
        "status": "review",
        "progress": 100,
        "pages": 2,
        "confidence": 0.88,
        "created_at": stamp(0, 9, 18),
        "error": None,
    },
    {
        "file_name": "evaluation_sheet_semester_5.png",
        "file_ext": "png",
        "status": "exported",
        "progress": 100,
        "pages": 1,
        "confidence": 0.94,
        "created_at": stamp(0, 8, 42),
        "error": None,
    },
    {
        "file_name": "receipt_october_print.pdf",
        "file_ext": "pdf",
        "status": "processing",
        "progress": 62,
        "pages": 3,
        "confidence": 0.72,
        "created_at": stamp(1, 16, 5),
        "error": None,
    },
    {
        "file_name": "student_records_batch.jpg",
        "file_ext": "jpg",
        "status": "queued",
        "progress": 0,
        "pages": 1,
        "confidence": None,
        "created_at": stamp(2, 11, 30),
        "error": None,
    },
    {
        "file_name": "vendor_bill_7781.pdf",
        "file_ext": "pdf",
        "status": "exported",
        "progress": 100,
        "pages": 1,
        "confidence": 0.96,
        "created_at": stamp(3, 14, 12),
        "error": None,
    },
    {
        "file_name": "prescription_scan_04.png",
        "file_ext": "png",
        "status": "failed",
        "progress": 0,
        "pages": 1,
        "confidence": None,
        "created_at": stamp(4, 10, 2),
        "error": "Page image could not be decoded.",
    },
    {
        "file_name": "attendance_sheet_week_12.pdf",
        "file_ext": "pdf",
        "status": "review",
        "progress": 100,
        "pages": 2,
        "confidence": 0.79,
        "created_at": stamp(5, 15, 48),
        "error": None,
    },
    {
        "file_name": "old_invoice_2025.pdf",
        "file_ext": "pdf",
        "status": "expired",
        "progress": 100,
        "pages": 2,
        "confidence": 0.83,
        "created_at": stamp(6, 9, 5),
        "error": None,
    },
]


def main() -> None:
    """Seed, reset, or clear sample job records in the application database."""
    app = create_app()
    reset = "--reset" in sys.argv
    clear = "--clear" in sys.argv

    if reset and clear:
        print("Choose either --reset or --clear, not both.")
        raise SystemExit(2)

    with app.app_context():
        db = get_db()
        existing = db.execute(
            "SELECT COUNT(*) FROM jobs WHERE is_sample = 1"
        ).fetchone()[0]

        if clear:
            db.execute("DELETE FROM jobs WHERE is_sample = 1")
            db.commit()
            print(f"Removed {existing} sample jobs.")
            return
        if existing and not reset:
            print(
                f"{existing} sample jobs already exist. "
                "Run with --reset to replace them or --clear to remove them."
            )
            return
        if reset:
            db.execute("DELETE FROM jobs WHERE is_sample = 1")

        for sample in SAMPLES:
            job_id = uuid.uuid4().hex
            db.execute(
                """
                INSERT INTO jobs (
                    id, file_name, file_ext, status, progress, pages,
                    confidence, created_at, updated_at, error, is_sample
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                """,
                (
                    job_id,
                    sample["file_name"],
                    sample["file_ext"],
                    sample["status"],
                    sample["progress"],
                    sample["pages"],
                    sample["confidence"],
                    sample["created_at"],
                    sample["created_at"],
                    sample["error"],
                ),
            )
        db.commit()
        total = db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
        print(f"Seeded {len(SAMPLES)} sample jobs. Total jobs: {total}.")


if __name__ == "__main__":
    main()
