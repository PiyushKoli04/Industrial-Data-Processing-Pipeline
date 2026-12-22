from __future__ import annotations

from db import get_db
from tests.phase2_fixtures import make_result, seed_result


def test_home_cards_show_detected_document_type(client, app):
    with app.app_context():
        db = get_db()
        db.execute(
            "UPDATE jobs SET document_type = ?, document_type_confidence = ? WHERE id = ?",
            ("invoice", 0.7917, "a" * 32),
        )
        db.commit()

    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Detected document type" in html
    assert "Invoice" in html
    assert "79%" in html


def test_home_page(client):
    response = client.get("/")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Hello, Navin" in html
    assert "invoice_1042.pdf" in html
    assert "Your documents" in html
    assert "csrf-token" in html
    assert "/static/js/home.js" in html


def test_stats_page(client):
    response = client.get("/stats")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Total documents" in html
    assert "Needs review" in html


def test_templates_page_empty_state(client):
    response = client.get("/templates")
    assert response.status_code == 200
    assert "No templates yet" in response.get_data(as_text=True)


def test_settings_page(client):
    response = client.get("/settings")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Standard" in html
    assert "Tesseract" in html
    assert "Statistical classifier" in html
    assert "Rules baseline" in html
    assert "verified labels" in html


def test_job_detail_page(client):
    response = client.get("/jobs/" + "a" * 32)
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "invoice_1042.pdf" in html
    assert "Needs review" in html


def test_job_detail_not_found(client):
    response = client.get("/jobs/missing")
    assert response.status_code == 404
    assert "Page not found" in response.get_data(as_text=True)


def test_review_page_shows_fields_tables_and_schema_editor(client, app):
    result = make_result()
    seed_result(app, result)

    response = client.get(f"/jobs/{result.job_id}/review")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Review workspace" in html
    assert "Field corrections" in html
    assert "Table corrections" in html
    assert "Schema editor" in html
    assert "Export Excel" in html
    assert "Output preview" in html
    assert "Simple mode" in html
    assert "Approve &amp; Export" in html
    assert "data-approve-export" in html
    assert "data-toggle-advanced" in html
    assert "data-advanced-panel hidden" in html
    assert "0042" in html
    assert 'type="date"' in html
    assert 'value="2026-04-12"' in html
    assert 'type="number"' in html
    assert 'step="any"' in html
    assert "data-review-page" in html
    assert "/static/js/review.js" in html


def test_review_page_redirects_without_a_result(client):
    response = client.get("/jobs/" + "a" * 32 + "/review")
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/jobs/" + "a" * 32)


def test_job_detail_links_to_review_when_result_exists(client, app):
    result = make_result()
    seed_result(app, result)
    response = client.get(f"/jobs/{result.job_id}")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert f"/jobs/{result.job_id}/review" in html
    assert "Document type" in html
    assert "Detected document type" in html


def test_page_not_found(client):
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert "Page not found" in response.get_data(as_text=True)
