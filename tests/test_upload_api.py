from __future__ import annotations

import io

import pytest

from db import get_job
from services.ocr import TesseractEngine, find_tesseract
from tests.helpers import csrf_token, image_bytes, pdf_bytes


def upload(client, filename: str, payload: bytes):
    token = csrf_token(client)
    return client.post(
        "/api/documents",
        data={"files": (io.BytesIO(payload), filename)},
        headers={"X-CSRF-Token": token},
        content_type="multipart/form-data",
    )


def test_upload_digital_pdf_creates_review_job(client):
    response = upload(client, "invoice_upload.pdf", pdf_bytes(pages=2))
    assert response.status_code == 201
    payload = response.get_json()
    assert payload["count"] == 1
    assert payload["errors"] == []
    job = payload["jobs"][0]
    assert job["status"] in ("review", "ready")
    assert job["pages"] == 2
    assert job["href"] == f"/jobs/{job['id']}"
    assert job["document_type"] == "invoice"
    assert job["document_type_label"] == "Invoice"
    assert job["document_type_is_unknown"] is False

    status = client.get(f"/api/jobs/{job['id']}").get_json()
    assert status["status"] in ("review", "ready")
    assert status["result_ready"] is True
    assert status["stage"] in ("Text extraction complete", "Ready")

    result = client.get(f"/api/jobs/{job['id']}/result")
    assert result.status_code == 200
    contract = result.get_json()
    assert contract["contract_version"] == "1.0"
    assert len(contract["pages"]) == 2
    assert "INVOICE" in contract["pages"][0]["text"].upper()
    assert len(contract["pages"][0]["words"]) >= 5

    page = client.get(f"/api/jobs/{job['id']}/pages/1")
    assert page.status_code == 200
    assert page.mimetype == "image/png"
    assert page.data.startswith(b"\x89PNG")

    thumb = client.get(f"/api/jobs/{job['id']}/pages/1?thumb=1")
    assert thumb.status_code == 200
    assert thumb.data.startswith(b"\x89PNG")

    assert client.get(f"/api/jobs/{job['id']}/pages/3").status_code == 404
    assert client.get("/api/jobs/missing/result").status_code == 404


def test_upload_requires_csrf(client):
    response = client.post(
        "/api/documents",
        data={"files": (io.BytesIO(pdf_bytes()), "invoice.pdf")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 403
    assert response.get_json()["error"] == "Invalid or missing CSRF token."


def test_upload_without_files_is_rejected(client):
    token = csrf_token(client)
    response = client.post("/api/documents", headers={"X-CSRF-Token": token})
    assert response.status_code == 400
    assert "No files" in response.get_json()["error"]


def test_upload_rejects_unsupported_extension(client):
    response = upload(client, "malware.exe", b"MZ fake executable")
    assert response.status_code == 400
    payload = response.get_json()
    assert payload["count"] == 0
    assert "unsupported" in payload["errors"][0]["error"].lower()


def test_upload_rejects_corrupt_pdf(client):
    response = upload(client, "broken.pdf", b"%PDF-1.4\nnot a real pdf")
    assert response.status_code == 400
    assert response.get_json()["errors"]


def test_upload_stores_a_generated_name_not_the_original(client, app):
    response = upload(client, "../My Invoice.pdf", pdf_bytes())
    assert response.status_code == 201
    job = response.get_json()["jobs"][0]

    assert job["file_name"] == "My_Invoice.pdf"
    upload_dir = app.config["PATHS"]["uploads"] / job["id"]
    assert [path.name for path in upload_dir.iterdir()] == ["source.pdf"]
    with app.app_context():
        stored = get_job(job["id"])
    assert stored is not None
    assert stored["stored_name"] == "source.pdf"


def test_rejected_upload_leaves_no_stored_file(client, app):
    response = upload(client, "broken.pdf", b"%PDF-1.4\nnot a real pdf")
    assert response.status_code == 400
    uploads = app.config["PATHS"]["uploads"]
    assert [path for path in uploads.iterdir()] == []


def test_multi_document_upload_creates_one_job_per_file(client):
    token = csrf_token(client)
    response = client.post(
        "/api/documents",
        data={
            "files": [
                (io.BytesIO(pdf_bytes()), "first.pdf"),
                (io.BytesIO(pdf_bytes(pages=2)), "second.pdf"),
            ]
        },
        headers={"X-CSRF-Token": token},
        content_type="multipart/form-data",
    )

    assert response.status_code == 201
    payload = response.get_json()
    assert payload["count"] == 2
    assert len({job["id"] for job in payload["jobs"]}) == 2
    assert [job["pages"] for job in payload["jobs"]] == [1, 2]


def test_upload_accepts_good_files_and_reports_bad_ones(client):
    token = csrf_token(client)
    response = client.post(
        "/api/documents",
        data={
            "files": [
                (io.BytesIO(pdf_bytes()), "good.pdf"),
                (io.BytesIO(b"bad"), "bad.exe"),
            ]
        },
        headers={"X-CSRF-Token": token},
        content_type="multipart/form-data",
    )
    assert response.status_code == 201
    payload = response.get_json()
    assert payload["count"] == 1
    assert len(payload["errors"]) == 1
    assert payload["errors"][0]["file"] == "bad.exe"


def test_upload_request_over_global_limit_is_rejected(client):
    token = csrf_token(client)
    oversized = b"0" * (3 * 1024 * 1024)
    response = client.post(
        "/api/documents",
        data={"files": (io.BytesIO(oversized), "big.pdf")},
        headers={"X-CSRF-Token": token},
        content_type="multipart/form-data",
    )
    assert response.status_code == 413
    assert "2 MB" in response.get_json()["error"]


def test_scanned_image_upload_runs_ocr(client):
    if find_tesseract() is None:
        pytest.skip("Tesseract is not installed in this environment.")

    response = upload(
        client,
        "receipt.png",
        image_bytes(["SCANNED RECEIPT", "Total 99.50"]),
    )
    assert response.status_code == 201
    job = response.get_json()["jobs"][0]
    assert job["status"] in ("review", "ready")
    result = client.get(f"/api/jobs/{job['id']}/result").get_json()
    assert "SCANNED" in result["pages"][0]["text"].upper()


def test_ocr_failure_is_captured_per_job(client, app, monkeypatch, tmp_path):
    def broken_engine(config):
        return TesseractEngine(binary=tmp_path / "missing-tesseract.exe")

    monkeypatch.setattr("services.runner.get_engine", broken_engine)
    response = upload(client, "broken_ocr.png", image_bytes(["Hello", "World"]))
    assert response.status_code == 201
    job_id = response.get_json()["jobs"][0]["id"]

    status = client.get(f"/api/jobs/{job_id}").get_json()
    assert status["status"] == "failed"
    assert "Tesseract" in status["error"]
    assert client.get(f"/api/jobs/{job_id}/result").status_code == 409
