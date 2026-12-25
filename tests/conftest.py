from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402
from db import get_db  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key",
            "FIREBASE_AUTH_ENABLED": False,
            "SITE_PASSWORD": "",
            "APP_MODE": "offline",
            "REMOTE_SERVICE_URL": "",
            "REMOTE_SERVICE_TOKEN": "",
            "DATA_DIR": str(tmp_path / "data"),
            "MAX_UPLOAD_MB": 2,
            "RUN_JOBS_SYNC": True,
            "OCR_BACKEND": "tesseract",
            "TESSERACT_CMD": "",
        }
    )

    jobs = [
        {
            "id": "a" * 32,
            "file_name": "invoice_1042.pdf",
            "file_ext": "pdf",
            "status": "review",
            "progress": 100,
            "pages": 2,
            "confidence": 0.88,
            "created_at": "2026-12-04T10:00:00",
            "error": None,
        },
        {
            "id": "b" * 32,
            "file_name": "receipt_october.pdf",
            "file_ext": "pdf",
            "status": "exported",
            "progress": 100,
            "pages": 1,
            "confidence": 0.95,
            "created_at": "2026-12-03T11:00:00",
            "error": None,
        },
        {
            "id": "c" * 32,
            "file_name": "evaluation_sheet.png",
            "file_ext": "png",
            "status": "processing",
            "progress": 55,
            "pages": 1,
            "confidence": 0.72,
            "created_at": "2026-12-02T12:00:00",
            "error": None,
        },
        {
            "id": "d" * 32,
            "file_name": "prescription.png",
            "file_ext": "png",
            "status": "failed",
            "progress": 0,
            "pages": 1,
            "confidence": None,
            "created_at": "2026-12-01T13:00:00",
            "error": "Page image could not be decoded.",
        },
        {
            "id": "e" * 32,
            "file_name": "old_invoice.pdf",
            "file_ext": "pdf",
            "status": "expired",
            "progress": 100,
            "pages": 2,
            "confidence": 0.83,
            "created_at": "2026-11-28T14:00:00",
            "error": None,
        },
    ]

    with app.app_context():
        db = get_db()
        for job in jobs:
            db.execute(
                """
                INSERT INTO jobs (
                    id, file_name, file_ext, status, progress, pages,
                    confidence, created_at, updated_at, error, is_sample
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
                """,
                (
                    job["id"],
                    job["file_name"],
                    job["file_ext"],
                    job["status"],
                    job["progress"],
                    job["pages"],
                    job["confidence"],
                    job["created_at"],
                    job["created_at"],
                    job["error"],
                ),
            )
        db.commit()

    yield app


@pytest.fixture()
def client(app):
    return app.test_client()
