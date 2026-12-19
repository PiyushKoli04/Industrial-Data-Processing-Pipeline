from __future__ import annotations

import base64

import pytest

from app import create_app


def _auth_app(tmp_path, password: str = "secret-pass"):
    return create_app(
        {
            "TESTING": True,
            "SECRET_KEY": "test-secret-key",
            "SITE_PASSWORD": password,
            "DATA_DIR": str(tmp_path / "data"),
            "RUN_JOBS_SYNC": True,
            "OCR_BACKEND": "tesseract",
        }
    )


def _basic(username: str, password: str) -> str:
    token = base64.b64encode(f"{username}:{password}".encode()).decode("ascii")
    return f"Basic {token}"


def test_healthz_is_public_when_a_password_is_set(tmp_path):
    client = _auth_app(tmp_path).test_client()

    response = client.get("/healthz")

    assert response.status_code == 200
    assert response.get_json() == {"status": "ok"}


def test_site_password_gates_everything_else(tmp_path):
    client = _auth_app(tmp_path).test_client()

    anonymous = client.get("/")
    assert anonymous.status_code == 401
    assert anonymous.headers["WWW-Authenticate"].startswith("Basic")

    wrong = client.get("/", headers={"Authorization": _basic("docu", "wrong")})
    assert wrong.status_code == 401

    allowed = client.get("/", headers={"Authorization": _basic("docu", "secret-pass")})
    assert allowed.status_code == 200


def test_no_password_keeps_local_behaviour(tmp_path):
    app = _auth_app(tmp_path, password="")
    response = app.test_client().get("/")

    assert response.status_code == 200


def test_render_deployment_without_a_password_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER", "true")

    with pytest.raises(RuntimeError, match="SITE_PASSWORD"):
        create_app(
            {
                "TESTING": True,
                "SECRET_KEY": "test-secret-key",
                "SITE_PASSWORD": "",
                "DATA_DIR": str(tmp_path / "data"),
                "RUN_JOBS_SYNC": True,
                "OCR_BACKEND": "tesseract",
            }
        )


def test_render_deployment_with_a_password_still_authenticates(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("RENDER", "true")
    client = _auth_app(tmp_path).test_client()

    assert client.get("/").status_code == 401
    assert (
        client.get(
            "/", headers={"Authorization": _basic("docu", "secret-pass")}
        ).status_code
        == 200
    )


def test_fast_path_confidence_is_loaded_from_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OCR_FAST_CONFIDENCE", "0.85")
    monkeypatch.setenv("OCR_BACKEND", "auto")
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))

    app = create_app()

    assert app.config["OCR_FAST_CONFIDENCE"] == 0.85
