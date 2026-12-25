"""Shared helpers for account, authorization and history tests."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from app import create_app
from db import get_db
from services import accounts
from services.passwords import hash_password

DEFAULT_PASSWORD = "Bluepeak-Trail-4821"
_CSRF_RE = re.compile(r'name="csrf-token" content="([^"]+)"')
_HIDDEN_CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
_TOKEN_RE = re.compile(r"token=([A-Za-z0-9_\-]+)")


def make_app(tmp_path: Path, **overrides):
    config = {
        "TESTING": True,
        "TESTING_LEGACY_AUTH": False,
        "SECRET_KEY": "test-secret-key",
        "SITE_PASSWORD": "",
        "APP_MODE": "offline",
        "REMOTE_SERVICE_URL": "",
        "REMOTE_SERVICE_TOKEN": "",
        "DATA_DIR": str(tmp_path / "data"),
        "MAX_UPLOAD_MB": 2,
        "RUN_JOBS_SYNC": True,
        "OCR_BACKEND": "tesseract",
        "TESSERACT_CMD": "",
        "DEV_EMAIL_LINKS": False,
        "CLAIM_LEGACY_DATA": False,
    }
    config.update(overrides)
    return create_app(config)


def csrf_from(response) -> str:
    html = response.get_data(as_text=True)
    match = _CSRF_RE.search(html) or _HIDDEN_CSRF_RE.search(html)
    assert match is not None, "no CSRF token rendered"
    return match.group(1)


def make_user(
    app,
    email: str,
    name: str,
    password: str = DEFAULT_PASSWORD,
    *,
    is_admin: bool | None = None,
    verified: bool = True,
    email_verified: bool = True,
):
    with app.app_context():
        return accounts.create_user(
            email,
            name,
            hash_password(password),
            is_admin=is_admin,
            email_verified=email_verified,
        )


def get_users(app) -> list[dict]:
    with app.app_context():
        rows = get_db().execute("SELECT * FROM users ORDER BY created_at, id").fetchall()
        return [dict(row) for row in rows]


def post_form(client, path: str, data: dict, token: str, **kwargs):
    payload = {**data, "csrf_token": token}
    return client.post(path, data=payload, **kwargs)


def signup(
    client,
    *,
    email: str,
    name: str,
    password: str = DEFAULT_PASSWORD,
    confirm: str | None = None,
    remember: bool | None = None,
    next_target: str | None = None,
    token: str | None = None,
    **kwargs,
):
    if token is None:
        page = client.get("/signup")
        assert page.status_code == 200
        token = csrf_from(page)
    data = {
        "name": name,
        "email": email,
        "password": password,
        "confirm_password": password if confirm is None else confirm,
    }
    if remember:
        data["remember"] = "1"
    if next_target is not None:
        data["next"] = next_target
    return post_form(client, "/signup", data, token, **kwargs)


def login(
    client,
    *,
    email: str,
    password: str,
    remember: bool = False,
    next_target: str | None = None,
    token: str | None = None,
    **kwargs,
):
    if token is None:
        page = client.get("/login")
        assert page.status_code == 200
        token = csrf_from(page)
    data = {"email": email, "password": password}
    if remember:
        data["remember"] = "1"
    if next_target is not None:
        data["next"] = next_target
    return post_form(client, "/login", data, token, **kwargs)


def logged_in_client(app, email: str, password: str = DEFAULT_PASSWORD):
    client = app.test_client()
    response = login(client, email=email, password=password)
    assert response.status_code == 302, response.get_data(as_text=True)[:500]
    return client


def csrf_for(client, path: str = "/") -> str:
    response = client.get(path)
    assert response.status_code == 200, (path, response.status_code)
    html = response.get_data(as_text=True)
    match = _CSRF_RE.search(html) or _HIDDEN_CSRF_RE.search(html)
    assert match is not None
    return match.group(1)


def csrf_header(token: str) -> dict[str, str]:
    return {"X-CSRF-Token": token}


def extract_token(message: str) -> str:
    match = _TOKEN_RE.search(message)
    assert match is not None, f"no token in message: {message!r}"
    return match.group(1)


def extract_link(message: str) -> str:
    match = re.search(r"https?://\S+", message)
    assert match is not None, f"no link in message: {message!r}"
    return match.group(0).rstrip(").,;")


def token_query(link: str) -> dict[str, str]:
    return parse_qs(urlsplit(link).query)
