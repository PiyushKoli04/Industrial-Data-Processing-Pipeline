from __future__ import annotations

import json
import re
from urllib.parse import parse_qs, urlsplit

import pytest

pytest.skip(
    "Firebase Google Sign-In is not wired into the merged local-auth build yet; "
    "the suite is kept for the planned Firebase integration decision.",
    allow_module_level=True,
)

from app import create_app
from db import (
    get_db,
    get_or_create_user,
    get_user_by_email,
    get_user_by_firebase_uid,
    get_user_by_id,
)
from routes.auth import safe_next_url
from services import firebase_auth
from services.firebase_auth import (
    FirebaseAuthError,
    FirebaseConfigError,
    firebase_web_config,
    normalize_claims,
    validate_firebase_config,
)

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

GOOGLE_PROFILE = {
    "firebase_uid": "firebase-uid-1",
    "email": "ada@example.com",
    "name": "Ada Lovelace",
    "picture": "https://lh3.googleusercontent.com/a/ada.png",
}

GOOGLE_CLAIMS = {
    "uid": "firebase-uid-1",
    "email": "Ada@Example.com",
    "email_verified": True,
    "name": "Ada Lovelace",
    "picture": "https://lh3.googleusercontent.com/a/ada.png",
    "firebase": {"sign_in_provider": "google.com"},
}


def _make_app(tmp_path, **overrides):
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
        "FIREBASE_AUTH_ENABLED": True,
        **WEB_CONFIG,
        "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT),
    }
    config.update(overrides)
    return create_app(config)


@pytest.fixture()
def firebase_app(tmp_path):
    return _make_app(tmp_path)


@pytest.fixture()
def firebase_client(firebase_app):
    return firebase_app.test_client()


@pytest.fixture()
def isolated_firebase_apps(monkeypatch):
    import firebase_admin

    monkeypatch.setattr(firebase_auth, "_SERVICE_APPS", {})
    yield
    for app in list(firebase_auth._SERVICE_APPS.values()):
        firebase_admin.delete_app(app)
    firebase_auth._SERVICE_APPS.clear()


def _csrf_token(html: str) -> str:
    match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    assert match is not None
    return match.group(1)


def _login(client, monkeypatch, profile=None, next_value="/"):
    profile = dict(GOOGLE_PROFILE if profile is None else profile)
    verify_calls = []

    def fake_verify(token):
        verify_calls.append(token)
        return dict(profile)

    monkeypatch.setattr(
        firebase_auth, "verify_firebase_id_token", fake_verify
    )
    token = _csrf_token(client.get("/login").get_data(as_text=True))
    response = client.post(
        "/auth/firebase",
        json={"idToken": "test-id-token", "next": next_value},
        headers={"X-CSRF-Token": token},
    )
    return response, verify_calls


def _next_param(location: str) -> str:
    query = parse_qs(urlsplit(location).query)
    assert "next" in query
    return query["next"][0]


def test_web_config_requires_public_fields_and_hides_extras():
    with pytest.raises(FirebaseConfigError, match="FIREBASE_API_KEY"):
        firebase_web_config({"FIREBASE_AUTH_DOMAIN": "demo.firebaseapp.com"})

    config = {
        **WEB_CONFIG,
        "FIREBASE_STORAGE_BUCKET": "demo-project.appspot.com",
        "FIREBASE_MESSAGING_SENDER_ID": "",
        "FIREBASE_MEASUREMENT_ID": "",
        "FIREBASE_PRIVATE_KEY": "super-secret-key",
        "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT),
    }
    web = firebase_web_config(config)
    assert web == {
        "apiKey": "demo-api-key",
        "authDomain": "demo-project.firebaseapp.com",
        "projectId": "demo-project",
        "appId": "1:123456789:web:abcdef",
        "storageBucket": "demo-project.appspot.com",
    }
    assert "super-secret-key" not in json.dumps(web)


def test_validate_firebase_config_accepts_supported_credential_sources(tmp_path):
    web = validate_firebase_config(
        {
            **WEB_CONFIG,
            "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT),
        }
    )
    assert web["apiKey"] == "demo-api-key"

    account_file = tmp_path / "firebase-service-account.json"
    account_file.write_text(json.dumps(SERVICE_ACCOUNT), encoding="utf-8")
    assert validate_firebase_config(
        {**WEB_CONFIG, "FIREBASE_SERVICE_ACCOUNT_FILE": str(account_file)}
    )["projectId"] == "demo-project"

    individual = validate_firebase_config(
        {
            **WEB_CONFIG,
            "FIREBASE_CLIENT_EMAIL": SERVICE_ACCOUNT["client_email"],
            "FIREBASE_PRIVATE_KEY": (
                "-----BEGIN PRIVATE KEY-----\\nfake\\n-----END PRIVATE KEY-----\\n"
            ),
        }
    )
    assert individual["appId"] == "1:123456789:web:abcdef"


def test_validate_firebase_config_rejects_missing_or_invalid_credentials(tmp_path):
    with pytest.raises(FirebaseConfigError, match="server credentials"):
        validate_firebase_config(dict(WEB_CONFIG))

    with pytest.raises(FirebaseConfigError, match="not valid JSON"):
        validate_firebase_config(
            {**WEB_CONFIG, "FIREBASE_SERVICE_ACCOUNT_JSON": "{broken"}
        )

    with pytest.raises(FirebaseConfigError, match="FIREBASE_CLIENT_EMAIL"):
        validate_firebase_config(
            {**WEB_CONFIG, "FIREBASE_CLIENT_EMAIL": "only-email@example.com"}
        )

    with pytest.raises(FirebaseConfigError, match="missing"):
        validate_firebase_config(
            {
                **WEB_CONFIG,
                "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(
                    {"type": "service_account", "project_id": "demo-project"}
                ),
            }
        )

    with pytest.raises(FirebaseConfigError, match="could not be read"):
        validate_firebase_config(
            {
                **WEB_CONFIG,
                "FIREBASE_SERVICE_ACCOUNT_FILE": str(tmp_path / "missing.json"),
            }
        )


def test_normalize_claims_accepts_verified_google_profile():
    profile = normalize_claims(GOOGLE_CLAIMS)
    assert profile == GOOGLE_PROFILE

    insecure_picture = normalize_claims(
        {**GOOGLE_CLAIMS, "picture": "http://example.com/avatar.png"}
    )
    assert insecure_picture["picture"] == ""


def test_normalize_claims_rejects_non_google_and_unverified_accounts():
    with pytest.raises(FirebaseAuthError, match="Google sign-in"):
        normalize_claims(
            {
                **GOOGLE_CLAIMS,
                "firebase": {"sign_in_provider": "password"},
            }
        )
    with pytest.raises(FirebaseAuthError, match="verified email"):
        normalize_claims({**GOOGLE_CLAIMS, "email_verified": False})
    with pytest.raises(FirebaseAuthError, match="verified email"):
        normalize_claims({**GOOGLE_CLAIMS, "email": ""})
    with pytest.raises(FirebaseAuthError, match="user ID"):
        normalize_claims({**GOOGLE_CLAIMS, "uid": ""})
    with pytest.raises(FirebaseAuthError):
        normalize_claims("not-a-mapping")


def test_verify_id_token_uses_firebase_admin(monkeypatch):
    from firebase_admin import auth as admin_auth

    app_sentinel = object()
    calls = {}

    def fake_verify(token, app=None, check_revoked=False):
        calls["token"] = token
        calls["app"] = app
        calls["check_revoked"] = check_revoked
        return dict(GOOGLE_CLAIMS)

    monkeypatch.setattr(firebase_auth, "_get_firebase_app", lambda config: app_sentinel)
    monkeypatch.setattr(admin_auth, "verify_id_token", fake_verify)

    profile = firebase_auth.verify_firebase_id_token(
        " token-123 ",
        config={
            **WEB_CONFIG,
            "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT),
        },
    )
    assert profile == GOOGLE_PROFILE
    assert calls == {
        "token": "token-123",
        "app": app_sentinel,
        "check_revoked": True,
    }


def test_verify_id_token_rejects_missing_and_failed_tokens_without_leaking(
    monkeypatch, caplog
):
    from firebase_admin import auth as admin_auth

    monkeypatch.setattr(firebase_auth, "_get_firebase_app", lambda config: object())
    token_calls = []

    def failing_verify(token, app=None, check_revoked=False):
        token_calls.append(token)
        raise ValueError("invalid token super-secret-token")

    monkeypatch.setattr(admin_auth, "verify_id_token", failing_verify)
    config = {
        **WEB_CONFIG,
        "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT),
    }

    with pytest.raises(FirebaseAuthError, match="could not be verified"):
        firebase_auth.verify_firebase_id_token(
            "super-secret-token", config=config
        )
    assert token_calls == ["super-secret-token"]
    assert "super-secret-token" not in caplog.text

    with pytest.raises(FirebaseAuthError, match="Missing or invalid"):
        firebase_auth.verify_firebase_id_token("", config=config)
    with pytest.raises(FirebaseAuthError, match="Missing or invalid"):
        firebase_auth.verify_firebase_id_token("x" * 20000, config=config)
    assert token_calls == ["super-secret-token"]


def test_admin_app_initialization_accepts_valid_service_account(
    monkeypatch, isolated_firebase_apps
):
    import firebase_admin
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ).decode("ascii")
    account = {
        **SERVICE_ACCOUNT,
        "project_id": "docusheet-init-test",
        "private_key": pem,
    }
    app = firebase_auth._get_firebase_app(
        {
            **WEB_CONFIG,
            "FIREBASE_PROJECT_ID": "docusheet-init-test",
            "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(account),
        }
    )
    assert app.project_id == "docusheet-init-test"
    assert app.credential.service_account_email == account["client_email"]
    assert app.credential.get_credential() is not None
    assert firebase_admin.get_app(app.name) is app


def test_invalid_service_account_key_is_reported_as_config_error(
    isolated_firebase_apps,
):
    app = firebase_auth._get_firebase_app(
        {
            **WEB_CONFIG,
            "FIREBASE_PROJECT_ID": "docusheet-invalid-key-test",
            "FIREBASE_SERVICE_ACCOUNT_JSON": json.dumps(SERVICE_ACCOUNT),
        }
    )
    # Initialization stays lazy so token verification is testable without real
    # keys, but any real credential use fails closed with a config error.
    with pytest.raises(FirebaseConfigError, match="credentials could not be initialized"):
        app.credential.get_credential()


def test_get_or_create_user_persists_and_deduplicates(firebase_app):
    with firebase_app.app_context():
        created = get_or_create_user(
            firebase_uid=" uid-1 ",
            email=" Ada@Example.COM ",
            name=" Ada Lovelace ",
            picture="https://lh3.googleusercontent.com/a/ada.png",
        )
        assert created["id"] > 0
        assert created["firebase_uid"] == "uid-1"
        assert created["email"] == "ada@example.com"
        assert created["name"] == "Ada Lovelace"
        assert created["picture"] == "https://lh3.googleusercontent.com/a/ada.png"
        assert created["created_at"]
        assert created["updated_at"]
        assert created["last_login_at"]

        updated = get_or_create_user(
            firebase_uid="uid-1",
            email="ADA@example.com",
            name="Ada Byron",
            picture="",
        )
        assert updated["id"] == created["id"]
        assert updated["name"] == "Ada Byron"
        assert updated["picture"] == created["picture"]
        assert get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1

        relinked = get_or_create_user(
            firebase_uid="uid-2",
            email="ada@example.com",
            name="Ada Lovelace",
            picture="https://lh3.googleusercontent.com/a/new.png",
        )
        assert relinked["id"] == created["id"]
        assert relinked["firebase_uid"] == "uid-2"
        assert relinked["picture"].endswith("/new.png")
        assert get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0] == 1

        other = get_or_create_user(
            firebase_uid="uid-3",
            email="grace@example.com",
            name="Grace Hopper",
        )
        assert other["id"] != created["id"]
        assert get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0] == 2

        assert get_user_by_firebase_uid("uid-2")["email"] == "ada@example.com"
        assert get_user_by_email("GRACE@EXAMPLE.COM")["firebase_uid"] == "uid-3"
        assert get_user_by_id(other["id"])["name"] == "Grace Hopper"
        assert get_user_by_id("not-an-id") is None
        assert get_user_by_firebase_uid("") is None
        assert get_user_by_email("  ") is None

        with pytest.raises(ValueError, match="firebase_uid"):
            get_or_create_user(firebase_uid="", email="someone@example.com")
        with pytest.raises(ValueError, match="email"):
            get_or_create_user(firebase_uid="uid-x", email="")


def test_login_page_and_public_routes_are_accessible(firebase_client):
    login = firebase_client.get("/login")

    assert login.status_code == 200
    html = login.get_data(as_text=True)
    assert "Continue with Google" in html
    assert "demo-api-key" in html
    assert "demo-project.firebaseapp.com" in html
    assert 'id="firebase-web-config"' in html
    assert "/static/js/login.js" in html
    assert "/static/css/login.css" in html
    assert "firebase-adminsdk@demo-project.iam.gserviceaccount.com" not in html
    assert "BEGIN PRIVATE KEY" not in html
    assert "FIREBASE_SERVICE_ACCOUNT_JSON" not in html

    csp = login.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp
    assert "frame-ancestors 'none'" in csp
    assert "https://www.gstatic.com" in csp
    assert "frame-src https://accounts.google.com" in csp
    assert "unsafe-inline" not in csp

    assert firebase_client.get("/healthz").get_json() == {"status": "ok"}
    assert firebase_client.get("/static/js/login.js").status_code == 200
    assert firebase_client.get("/static/css/login.css").status_code == 200


def test_protected_pages_redirect_to_login_and_api_returns_401(firebase_client):
    home = firebase_client.get("/")
    assert home.status_code == 302
    assert urlsplit(home.headers["Location"]).path == "/login"
    assert _next_param(home.headers["Location"]) == "/"

    job = firebase_client.get("/jobs/missing?tab=1")
    assert job.status_code == 302
    assert urlsplit(job.headers["Location"]).path == "/login"
    assert _next_param(job.headers["Location"]) == "/jobs/missing?tab=1"

    templates = firebase_client.get("/templates")
    assert templates.status_code == 302
    assert urlsplit(templates.headers["Location"]).path == "/login"

    api = firebase_client.get("/api/jobs")
    assert api.status_code == 401
    assert api.get_json() == {"error": "Authentication required."}

    post_api = firebase_client.post("/api/documents")
    assert post_api.status_code == 401
    assert post_api.get_json() == {"error": "Authentication required."}


def test_safe_next_url_only_allows_internal_paths(firebase_app):
    with firebase_app.test_request_context():
        assert safe_next_url(None) == "/"
        assert safe_next_url("") == "/"
        assert safe_next_url("/") == "/"
        assert safe_next_url("/jobs/abc?tab=1#top") == "/jobs/abc?tab=1#top"
        for unsafe in (
            "https://evil.example/steal",
            "//evil.example/steal",
            "/\\evil.example/steal",
            "javascript:alert(1)",
            "/login?next=/",
            "/auth/logout",
            "/logout",
            "/jobs\nLocation: https://evil.example",
        ):
            assert safe_next_url(unsafe) == "/"


def test_firebase_login_requires_csrf_and_token(firebase_client):
    csrf = _csrf_token(firebase_client.get("/login").get_data(as_text=True))

    no_csrf = firebase_client.post(
        "/auth/firebase", json={"idToken": "test-id-token"}
    )
    assert no_csrf.status_code == 403
    assert no_csrf.get_json()["error"] == "Invalid or missing CSRF token."

    missing = firebase_client.post(
        "/auth/firebase", json={}, headers={"X-CSRF-Token": csrf}
    )
    assert missing.status_code == 400
    assert missing.get_json()["error"] == "Missing Google sign-in token."

    blank = firebase_client.post(
        "/auth/firebase",
        json={"idToken": "   "},
        headers={"X-CSRF-Token": csrf},
    )
    assert blank.status_code == 400
    assert firebase_client.get("/api/jobs").status_code == 401


def test_firebase_login_rejects_invalid_token_and_misconfiguration(
    firebase_app, monkeypatch
):
    client = firebase_app.test_client()

    def invalid_token(token):
        raise FirebaseAuthError("Only Google sign-in is supported.")

    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", invalid_token)
    csrf = _csrf_token(client.get("/login").get_data(as_text=True))
    rejected = client.post(
        "/auth/firebase",
        json={"idToken": "test-id-token"},
        headers={"X-CSRF-Token": csrf},
    )
    assert rejected.status_code == 401
    assert rejected.get_json()["error"] == "Only Google sign-in is supported."

    def misconfigured(token):
        raise FirebaseConfigError("server misconfigured")

    monkeypatch.setattr(firebase_auth, "verify_firebase_id_token", misconfigured)
    unavailable = client.post(
        "/auth/firebase",
        json={"idToken": "test-id-token"},
        headers={"X-CSRF-Token": csrf},
    )
    assert unavailable.status_code == 503
    assert unavailable.get_json()["error"] == "Google sign-in is temporarily unavailable."

    with firebase_app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0
    assert client.get("/api/jobs").status_code == 401


def test_firebase_login_works_with_patched_admin_verify(
    firebase_app, monkeypatch, isolated_firebase_apps
):
    from firebase_admin import auth as admin_auth

    calls = []

    def fake_admin_verify(token, app=None, check_revoked=False):
        calls.append((token, app.project_id, check_revoked))
        return dict(GOOGLE_CLAIMS)

    monkeypatch.setattr(admin_auth, "verify_id_token", fake_admin_verify)
    client = firebase_app.test_client()
    csrf = _csrf_token(client.get("/login").get_data(as_text=True))
    response = client.post(
        "/auth/firebase",
        json={"idToken": "test-id-token", "next": "/stats"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    assert response.get_json()["redirect"] == "/stats"
    assert calls == [("test-id-token", "demo-project", True)]
    assert client.get("/api/jobs").status_code == 200


def test_firebase_login_creates_session_and_user(firebase_app, monkeypatch):
    client = firebase_app.test_client()
    csrf_before = _csrf_token(client.get("/login").get_data(as_text=True))

    response, verify_calls = _login(client, monkeypatch)

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["ok"] is True
    assert payload["redirect"] == "/"
    assert payload["user"]["name"] == "Ada Lovelace"
    assert payload["user"]["email"] == "ada@example.com"
    assert payload["user"]["picture"] == GOOGLE_PROFILE["picture"]
    assert verify_calls == ["test-id-token"]

    with client.session_transaction() as sess:
        assert sess["user_id"] == payload["user"]["id"]
        assert sess["firebase_uid"] == "firebase-uid-1"
        assert sess.permanent is True
        assert sess["csrf_token"] != csrf_before

    with firebase_app.app_context():
        user = get_user_by_firebase_uid("firebase-uid-1")
        assert user is not None
        assert user["id"] == payload["user"]["id"]
        assert user["email"] == "ada@example.com"
        assert user["name"] == "Ada Lovelace"
        assert user["picture"] == GOOGLE_PROFILE["picture"]

    dashboard = client.get("/")
    assert dashboard.status_code == 200
    html = dashboard.get_data(as_text=True)
    assert "Hello, Ada" in html
    assert "Ada Lovelace" in html
    assert "ada@example.com" in html
    assert GOOGLE_PROFILE["picture"] in html
    assert 'action="/auth/logout"' in html
    assert "Sign out" in html
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/templates").status_code == 200

    redirected = client.get("/login?next=/stats")
    assert redirected.status_code == 302
    assert redirected.headers["Location"].endswith("/stats")
    unsafe = client.get("/login?next=https://evil.example/steal")
    assert unsafe.status_code == 302
    assert unsafe.headers["Location"].endswith("/")


def test_firebase_login_form_post_redirects_to_dashboard(
    firebase_app, monkeypatch
):
    monkeypatch.setattr(
        firebase_auth,
        "verify_firebase_id_token",
        lambda token: dict(GOOGLE_PROFILE),
    )
    client = firebase_app.test_client()
    csrf = _csrf_token(client.get("/login").get_data(as_text=True))
    response = client.post(
        "/auth/firebase",
        data={"idToken": "test-id-token", "next": "/templates", "csrf_token": csrf},
    )
    assert response.status_code == 303
    assert response.headers["Location"].endswith("/templates")
    assert client.get("/api/jobs").status_code == 200
    assert client.get("/templates").status_code == 200


def test_repeated_login_updates_same_user_and_sanitizes_next(
    firebase_app, monkeypatch
):
    first_client = firebase_app.test_client()
    first, _ = _login(
        first_client,
        monkeypatch,
        next_value="/jobs/abc?tab=1",
    )
    assert first.status_code == 200
    assert first.get_json()["redirect"] == "/jobs/abc?tab=1"

    second_client = firebase_app.test_client()
    second, _ = _login(
        second_client,
        monkeypatch,
        profile={**GOOGLE_PROFILE, "name": "Ada Byron"},
        next_value="https://evil.example/steal",
    )
    assert second.status_code == 200
    assert second.get_json()["redirect"] == "/"
    assert second.get_json()["user"]["id"] == first.get_json()["user"]["id"]

    with firebase_app.app_context():
        rows = get_db().execute("SELECT * FROM users").fetchall()
        assert len(rows) == 1
        assert rows[0]["name"] == "Ada Byron"


def test_logout_is_csrf_protected_and_clears_session(firebase_app, monkeypatch):
    client = firebase_app.test_client()
    login, _ = _login(client, monkeypatch)
    assert login.status_code == 200
    user_id = login.get_json()["user"]["id"]

    csrf = _csrf_token(client.get("/").get_data(as_text=True))
    blocked = client.post("/auth/logout")
    assert blocked.status_code == 403
    assert blocked.get_json()["error"] == "Invalid or missing CSRF token."
    assert client.get("/api/jobs").status_code == 200

    logout = client.post("/auth/logout", data={"csrf_token": csrf})
    assert logout.status_code == 303
    assert logout.headers["Location"].endswith("/login")
    with client.session_transaction() as sess:
        assert "user_id" not in sess
        assert "firebase_uid" not in sess
    assert client.get("/api/jobs").status_code == 401
    home = client.get("/")
    assert home.status_code == 302
    assert urlsplit(home.headers["Location"]).path == "/login"

    # /logout is a supported POST alias and returns JSON when requested.
    relogin, _ = _login(client, monkeypatch)
    assert relogin.status_code == 200
    csrf = _csrf_token(client.get("/").get_data(as_text=True))
    json_logout = client.post(
        "/logout",
        json={},
        headers={"X-CSRF-Token": csrf, "Accept": "application/json"},
    )
    assert json_logout.status_code == 200
    assert json_logout.get_json() == {"ok": True}
    assert client.get("/api/jobs").status_code == 401

    with firebase_app.app_context():
        assert get_user_by_id(user_id) is not None


def test_stale_or_mismatched_session_is_cleared(firebase_app, monkeypatch):
    client = firebase_app.test_client()
    login, _ = _login(client, monkeypatch)
    assert login.status_code == 200

    with client.session_transaction() as sess:
        sess["firebase_uid"] = "someone-else"
    mismatch = client.get("/api/jobs")
    assert mismatch.status_code == 401
    with client.session_transaction() as sess:
        assert "user_id" not in sess

    with client.session_transaction() as sess:
        sess["user_id"] = 999999
        sess["firebase_uid"] = "missing-user"
    missing = client.get("/")
    assert missing.status_code == 302
    assert urlsplit(missing.headers["Location"]).path == "/login"
    with client.session_transaction() as sess:
        assert "user_id" not in sess


def test_firebase_disabled_preserves_basic_auth_and_login_redirect(app, client):
    disabled = client.get("/login")
    assert disabled.status_code == 302
    assert disabled.headers["Location"].endswith("/")

    csrf = _csrf_token(client.get("/").get_data(as_text=True))
    response = client.post(
        "/auth/firebase",
        json={"idToken": "test-id-token"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 404
    assert response.get_json()["error"] == "Firebase Authentication is not enabled."
    csp = client.get("/").headers["Content-Security-Policy"]
    assert "https://www.gstatic.com" not in csp
    assert "script-src 'self'" in csp


def test_render_accepts_firebase_auth_without_site_password(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    app = _make_app(tmp_path)
    client = app.test_client()

    assert app.config["SESSION_COOKIE_SECURE"] is True
    home = client.get("/")
    assert home.status_code == 302
    assert urlsplit(home.headers["Location"]).path == "/login"
    assert client.get("/login").status_code == 200
    assert client.get("/healthz").status_code == 200


def test_render_firebase_takes_precedence_over_site_password(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER", "true")
    app = _make_app(tmp_path, SITE_PASSWORD="secret-pass")
    client = app.test_client()

    response = client.get("/")
    assert response.status_code == 302
    assert urlsplit(response.headers["Location"]).path == "/login"


def test_render_firebase_misconfiguration_fails_closed(tmp_path, monkeypatch):
    monkeypatch.setenv("RENDER", "true")

    with pytest.raises(RuntimeError, match="FIREBASE_API_KEY"):
        _make_app(
            tmp_path,
            FIREBASE_API_KEY="",
            FIREBASE_SERVICE_ACCOUNT_JSON="",
        )
