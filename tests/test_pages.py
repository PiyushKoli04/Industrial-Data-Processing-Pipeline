from __future__ import annotations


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
    assert "Offline" in html
    assert "Tesseract" in html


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


def test_page_not_found(client):
    response = client.get("/does-not-exist")
    assert response.status_code == 404
    assert "Page not found" in response.get_data(as_text=True)
