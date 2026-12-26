"""Shared helpers for account, authorization and history tests."""

from __future__ import annotations

import json
import re
from pathlib import Path

from app import create_app
from db import get_db, get_or_create_user, get_user_by_email, update_user

WEB_CONFIG = {
    "FIREBASE_API_KEY": "demo-api-key",
    "FIREBASE_AUTH_DOMAIN": "demo-project.firebaseapp.com",
    "FIREBASE_PROJECT_ID": "demo-project",
    "FIREBASE_APP_ID": "1:123456789:web:abcdef",
}

SERVICE_ACCOUNT = {
    "type": "service_account",
    "project_id": "demo-project",
    "private_key": (
        "-----BEGIN PRIVATE KEY-----\nfake-test-key\n-----END PRIVATE KEY-----\n"
    ),
    "client_email": "firebase-adminsdk@demo-project.iam.gserviceaccount.com",
    "token_uri": "https://oauth2.googleapis.com/token",
}

_CSRF_RE = re.compile(r'name="csrf-token" content="([^"]+)"')
_HIDDEN_CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')


def make_app(tmp_path: Path, **overrides):
    config = {
        "TESTING": True,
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
        "CLAIM_LEGACY_DATA": False,
        "FIREBASE_AUTH_ENABLED": True,
        **WEB_CONFIG,
        "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT),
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
    password: str | None = None,
    *,
    is_admin: bool | None = None,
    verified: bool = True,
    email_verified: bool = True,
):
    """Create a Firebase-backed user row for tests."""
    with app.app_context():
        user = get_or_create_user(
            firebase_uid=f"firebase-uid-{email.strip().lower()}",
            email=email,
            name=name,
        )
        if is_admin is not None:
            user = update_user(user["id"], is_admin=1 if is_admin else 0)
        return user


def get_users(app) -> list[dict]:
    with app.app_context():
        rows = get_db().execute("SELECT * FROM users ORDER BY created_at, id").fetchall()
        return [dict(row) for row in rows]


def post_form(client, path: str, data: dict, token: str, **kwargs):
    payload = {**data, "csrf_token": token}
    return client.post(path, data=payload, **kwargs)


def logged_in_client(app, email: str, password: str | None = None):
    """Return a test client with a signed-in Firebase session for email."""
    with app.app_context():
        user = get_user_by_email(email)
        assert user is not None, f"no user for {email!r}"
    client = app.test_client()
    with client.session_transaction() as sess:
        sess["user_id"] = user["id"]
        sess["firebase_uid"] = user["firebase_uid"]
        sess["csrf_token"] = "test-csrf-token"
        sess.permanent = True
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
