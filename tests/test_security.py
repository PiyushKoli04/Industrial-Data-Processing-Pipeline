from __future__ import annotations

import re

import pytest

from services.storage import (
    InvalidUploadError,
    UnsafePathError,
    safe_join,
    sanitize_filename,
    validate_upload_metadata,
)


def test_safe_join_allows_nested_paths(tmp_path):
    result = safe_join(tmp_path, "job", "page.png")
    assert result == (tmp_path / "job" / "page.png").resolve()


def test_safe_join_blocks_traversal(tmp_path):
    with pytest.raises(UnsafePathError):
        safe_join(tmp_path, "..", "escape.txt")


def test_safe_join_blocks_absolute_escape(tmp_path):
    with pytest.raises(UnsafePathError):
        safe_join(tmp_path, str(tmp_path.parent / "outside.txt"))


def test_sanitize_filename_strips_paths():
    assert sanitize_filename("../../invoice.pdf") == "invoice.pdf"
    assert sanitize_filename("C:\\temp\\scan.png") == "scan.png"


def test_sanitize_filename_rejects_empty():
    with pytest.raises(InvalidUploadError):
        sanitize_filename("")


def test_validate_upload_metadata_accepts_supported_files():
    name, extension = validate_upload_metadata("Receipt One.PDF", 1024, 2 * 1024 * 1024)
    assert name == "Receipt_One.PDF"
    assert extension == "pdf"


def test_validate_upload_metadata_rejects_unsupported_type():
    with pytest.raises(InvalidUploadError):
        validate_upload_metadata("malware.exe", 1024, 1024 * 1024)


def test_validate_upload_metadata_rejects_empty_file():
    with pytest.raises(InvalidUploadError):
        validate_upload_metadata("empty.pdf", 0, 1024 * 1024)


def test_validate_upload_metadata_rejects_oversize_file():
    with pytest.raises(InvalidUploadError):
        validate_upload_metadata("big.pdf", 3 * 1024 * 1024, 2 * 1024 * 1024)


def test_csrf_token_required(app, client):
    @app.post("/api/_csrf-test")
    def csrf_test():
        return {"ok": True}

    page = client.get("/")
    assert page.status_code == 200
    match = re.search(r'name="csrf-token" content="([^"]+)"', page.get_data(as_text=True))
    assert match is not None
    token = match.group(1)

    blocked = client.post("/api/_csrf-test")
    assert blocked.status_code == 403
    assert blocked.get_json()["error"] == "Invalid or missing CSRF token."

    allowed = client.post("/api/_csrf-test", headers={"X-CSRF-Token": token})
    assert allowed.status_code == 200
    assert allowed.get_json() == {"ok": True}


def test_security_headers(client):
    response = client.get("/")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert "default-src 'self'" in response.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]


def test_page_uses_self_hosted_assets(client):
    html = client.get("/").get_data(as_text=True)
    assert "/static/css/tokens.css" in html
    css = client.get("/static/css/tokens.css").get_data(as_text=True)
    assert "../fonts/Outfit-Variable.ttf" in css
    assert client.get("/static/fonts/Outfit-Variable.ttf").status_code == 200
    assert "cdn" not in html.lower()
    assert "fonts.googleapis.com" not in html
