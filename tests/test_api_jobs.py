from __future__ import annotations


def test_jobs_list(client):
    response = client.get("/api/jobs")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["count"] == 5
    assert len(payload["jobs"]) == 5
    job = payload["jobs"][0]
    assert job["file_name"] == "invoice_1042.pdf"
    assert job["status_label"] == "Needs review"
    assert job["href"].startswith("/jobs/")
    assert job["document_type"] is None
    assert job["document_type_label"] is None


def test_jobs_list_includes_detected_document_type(client, app):
    from db import get_db

    with app.app_context():
        db = get_db()
        db.execute(
            "UPDATE jobs SET document_type = ?, document_type_confidence = ? WHERE id = ?",
            ("evaluation_sheet", 0.7805, "c" * 32),
        )
        db.commit()

    jobs = {job["id"]: job for job in client.get("/api/jobs").get_json()["jobs"]}
    job = jobs["c" * 32]
    assert job["document_type"] == "evaluation_sheet"
    assert job["document_type_label"] == "Evaluation sheet"
    assert job["document_type_confidence_pct"] == 78
    assert job["document_type_is_unknown"] is False


def test_extended_document_type_metadata_is_available():
    from services.formatting import document_type_meta

    finance = document_type_meta("financial_statement", 0.6854)
    assert finance["label"] == "Financial statement"
    assert finance["confidence_pct"] == 69
    table = document_type_meta("data_table", 0.7436)
    assert table["label"] == "Data table"
    assert table["confidence_pct"] == 74


def test_jobs_date_filter(client):
    response = client.get("/api/jobs?date=2026-12-02")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["count"] == 1
    assert payload["jobs"][0]["status"] == "processing"


def test_jobs_search_filter(client):
    response = client.get("/api/jobs?search=receipt")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["count"] == 1
    assert payload["jobs"][0]["file_name"] == "receipt_october.pdf"


def test_jobs_combined_filter(client):
    response = client.get("/api/jobs?date=2026-12-04&search=receipt")
    payload = response.get_json()
    assert response.status_code == 200
    assert payload["count"] == 0


def test_jobs_invalid_date(client):
    response = client.get("/api/jobs?date=not-a-date")
    assert response.status_code == 400
    assert "Invalid date" in response.get_json()["error"]


def test_jobs_search_too_long(client):
    response = client.get("/api/jobs?search=" + ("x" * 101))
    assert response.status_code == 400


def test_health_endpoint(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["mode"] == "offline"
    assert payload["version"] == "0.6.0"
    checks = {check["key"]: check for check in payload["checks"]}
    assert checks["database"]["status"] == "ok"
    assert checks["storage"]["status"] == "ok"
    assert checks["font"]["status"] == "ok"
    assert checks["schema_suggestions"]["status"] == "ok"
    assert "tesseract" in checks
    assert payload["status"] in {"ok", "attention", "error"}


def test_api_not_found_is_json(client):
    response = client.get("/api/unknown")
    assert response.status_code == 404
    assert response.get_json()["error"] == "Not found."
