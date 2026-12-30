from __future__ import annotations

import re

from db import get_user_by_email, get_user_by_id
from services import accounts
from services.passwords import hash_password, verify_password
from tests.account_helpers import (
    csrf_for,
    csrf_from,
    logged_in_client,
    make_app,
    make_user,
    post_form,
)

import routes.auth as auth_routes

PASSWORD = "Cobalt-Meadow-4821"
NEW_PASSWORD = "Silver-Harbor-7394"


def _local_user(app, email="river@example.com", name="River Stone", password=PASSWORD):
    with app.app_context():
        return accounts.create_user(email, name, hash_password(password))


def _email_login(client, email, password, next_value="/"):
    page = client.get("/login")
    assert page.status_code == 200
    token = csrf_from(page)
    return client.post(
        "/auth/login",
        data={
            "csrf_token": token,
            "email": email,
            "password": password,
            "next": next_value,
        },
    )


def test_login_page_offers_email_password_alongside_google(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    page = client.get("/login")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Continue with Google" in html
    assert "/static/js/login.js" in html
    assert 'id="firebase-web-config"' in html
    assert 'action="/auth/login"' in html
    assert 'name="email"' in html
    assert 'name="password"' in html
    assert "/forgot-password" in html
    assert "/signup" in html


def test_signup_creates_local_account_and_profile_has_password_form(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    page = client.get("/signup")
    assert page.status_code == 200
    assert "Create account" in page.get_data(as_text=True)
    token = csrf_from(page)

    response = client.post(
        "/signup",
        data={
            "csrf_token": token,
            "name": "River Stone",
            "email": "River@Example.com",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert response.status_code == 303
    assert response.headers["Location"].endswith("/")

    with app.app_context():
        user = get_user_by_email("river@example.com")
        assert user is not None
        assert user["has_local_password"] is True
        assert user["has_firebase_identity"] is False
        assert user["auth_provider"] == "local"
        assert user["password_hash"] and user["password_hash"] != PASSWORD
        assert verify_password(user["password_hash"], PASSWORD)
        user_id = user["id"]

    with client.session_transaction() as sess:
        assert sess["user_id"] == user_id
        assert sess["auth_version"] == 1
        assert "firebase_uid" not in sess
        assert sess.permanent is True
        assert sess["csrf_token"]

    profile = client.get("/profile")
    assert profile.status_code == 200
    html = profile.get_data(as_text=True)
    assert "Change password" in html
    assert 'action="/profile/password"' in html
    assert "Email &amp; password" in html

    # Signup rejects duplicate emails and mismatched passwords.
    other = app.test_client()
    token = csrf_from(other.get("/signup"))
    duplicate = other.post(
        "/signup",
        data={
            "csrf_token": token,
            "name": "Someone Else",
            "email": "river@example.com",
            "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )
    assert duplicate.status_code == 400
    assert "already exists" in duplicate.get_data(as_text=True)


def test_email_login_failure_success_session_and_logout(tmp_path):
    app = make_app(tmp_path)
    user = _local_user(app)
    client = app.test_client()

    missing_csrf = client.post(
        "/auth/login",
        data={"email": user["email"], "password": PASSWORD},
    )
    assert missing_csrf.status_code == 403

    wrong = _email_login(client, user["email"], "Wrong-Password-9999")
    assert wrong.status_code == 401
    assert "Incorrect email or password." in wrong.get_data(as_text=True)

    success = _email_login(client, user["email"], PASSWORD, next_value="/templates")
    assert success.status_code == 303
    assert success.headers["Location"].endswith("/templates")
    with client.session_transaction() as sess:
        assert sess["user_id"] == user["id"]
        assert sess["auth_version"] == 1
        assert "firebase_uid" not in sess
        assert sess["csrf_token"]

    home = client.get("/")
    assert home.status_code == 200
    html = home.get_data(as_text=True)
    assert "River Stone" in html
    assert "Upgrade to Pro" not in html
    assert 'action="/auth/logout"' in html

    token = csrf_for(client, "/profile")
    logout = client.post("/auth/logout", data={"csrf_token": token})
    assert logout.status_code == 303
    assert logout.headers["Location"].endswith("/login")
    assert client.get("/api/jobs").status_code == 401


def test_local_login_lockout_after_repeated_failures(tmp_path):
    app = make_app(tmp_path, LOCKOUT_THRESHOLD=3)
    _local_user(app)
    client = app.test_client()
    for _ in range(3):
        response = _email_login(client, "river@example.com", "Wrong-Password-9999")
        assert response.status_code == 401

    locked = _email_login(client, "river@example.com", PASSWORD)
    assert locked.status_code == 429
    assert "Too many attempts." in locked.get_data(as_text=True)


def test_password_change_updates_hash_and_invalidates_other_sessions(tmp_path):
    app = make_app(tmp_path)
    user = _local_user(app)
    first = app.test_client()
    second = app.test_client()
    assert _email_login(first, user["email"], PASSWORD).status_code == 303
    assert _email_login(second, user["email"], PASSWORD).status_code == 303

    token = csrf_for(first, "/profile")
    wrong_current = post_form(
        first,
        "/profile/password",
        {
            "current_password": "Wrong-Password-9999",
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
        token,
    )
    assert wrong_current.status_code == 400
    assert "Current password is incorrect." in wrong_current.get_data(as_text=True)

    mismatch = post_form(
        first,
        "/profile/password",
        {
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": "Different-Password-1111",
        },
        token,
    )
    assert mismatch.status_code == 400
    assert "Passwords do not match." in mismatch.get_data(as_text=True)

    changed = post_form(
        first,
        "/profile/password",
        {
            "current_password": PASSWORD,
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
        token,
    )
    assert changed.status_code == 302
    assert "password_changed=1" in changed.headers["Location"]

    with app.app_context():
        updated = get_user_by_id(user["id"])
        assert updated["auth_version"] == 2
        assert verify_password(updated["password_hash"], NEW_PASSWORD)
        assert not verify_password(updated["password_hash"], PASSWORD)

    with first.session_transaction() as sess:
        assert sess["auth_version"] == 2
    # The session that changed the password stays signed in.
    assert first.get("/profile").status_code == 200
    # Other sessions are invalidated by the auth version bump.
    second_profile = second.get("/profile")
    assert second_profile.status_code == 302
    assert "/login" in second_profile.headers["Location"]

    fresh = app.test_client()
    assert _email_login(fresh, user["email"], PASSWORD).status_code == 401
    assert _email_login(fresh, user["email"], NEW_PASSWORD).status_code == 303


def test_google_only_account_has_no_local_password_form(tmp_path):
    app = make_app(tmp_path)
    google_user = make_user(app, "google@example.com", "Google User")
    client = logged_in_client(app, "google@example.com")

    profile = client.get("/profile")
    assert profile.status_code == 200
    html = profile.get_data(as_text=True)
    assert "Google sign-in" in html
    assert "Google account" in html
    assert "no DocuSheet password" in html
    assert "Manage your password" in html
    assert "in your Google Account" in html
    assert 'action="/profile/password"' not in html
    assert 'id="profile-current-password"' not in html

    token = csrf_for(client, "/profile")
    blocked = post_form(
        client,
        "/profile/password",
        {
            "current_password": "",
            "new_password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
        token,
    )
    assert blocked.status_code == 400
    assert "Change your password in your Google Account." in blocked.get_data(
        as_text=True
    )
    with app.app_context():
        unchanged = get_user_by_id(google_user["id"])
        assert unchanged["has_local_password"] is False


def test_forgot_and_reset_password_flow_is_single_use(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    user = _local_user(app)
    sent = []

    def fake_send_email(to, subject, body):
        sent.append({"to": to, "subject": subject, "body": body})
        return True

    monkeypatch.setattr(auth_routes, "send_email", fake_send_email)
    client = app.test_client()

    page = client.get("/forgot-password")
    assert page.status_code == 200
    token = csrf_from(page)
    submitted = client.post(
        "/forgot-password",
        data={"csrf_token": token, "email": "river@example.com"},
    )
    assert submitted.status_code == 200
    assert "If an account with a DocuSheet password exists" in submitted.get_data(
        as_text=True
    )
    assert len(sent) == 1
    assert sent[0]["to"] == user["email"]
    match = re.search(r"/reset-password\?token=([A-Za-z0-9_\-]+)", sent[0]["body"])
    assert match is not None
    reset_token = match.group(1)

    # Unknown email gets the same generic response and sends nothing.
    unknown = client.post(
        "/forgot-password",
        data={"csrf_token": token, "email": "nobody@example.com"},
    )
    assert unknown.status_code == 200
    assert len(sent) == 1

    reset_page = client.get(f"/reset-password?token={reset_token}")
    assert reset_page.status_code == 200
    reset_csrf = csrf_from(reset_page)
    mismatch = client.post(
        "/reset-password",
        data={
            "csrf_token": reset_csrf,
            "token": reset_token,
            "password": NEW_PASSWORD,
            "confirm_password": "Different-Password-1111",
        },
    )
    assert mismatch.status_code == 400
    assert "Passwords do not match." in mismatch.get_data(as_text=True)

    reset_done = client.post(
        "/reset-password",
        data={
            "csrf_token": reset_csrf,
            "token": reset_token,
            "password": NEW_PASSWORD,
            "confirm_password": NEW_PASSWORD,
        },
    )
    assert reset_done.status_code == 303
    assert reset_done.headers["Location"].endswith("/login?reset=1")
    with app.app_context():
        updated = get_user_by_id(user["id"])
        assert updated["auth_version"] == 2
        assert verify_password(updated["password_hash"], NEW_PASSWORD)

    # The link is single-use.
    reuse = client.post(
        "/reset-password",
        data={
            "csrf_token": reset_csrf,
            "token": reset_token,
            "password": "Another-Str0ng-Pass-55",
            "confirm_password": "Another-Str0ng-Pass-55",
        },
    )
    assert reuse.status_code == 400
    assert "invalid or has expired" in reuse.get_data(as_text=True)


def test_google_only_account_does_not_receive_password_reset(tmp_path, monkeypatch):
    app = make_app(tmp_path)
    make_user(app, "google@example.com", "Google User")
    sent = []
    monkeypatch.setattr(
        auth_routes,
        "send_email",
        lambda *args, **kwargs: sent.append(args) or True,
    )
    client = app.test_client()
    token = csrf_from(client.get("/forgot-password"))
    response = client.post(
        "/forgot-password",
        data={"csrf_token": token, "email": "google@example.com"},
    )
    assert response.status_code == 200
    assert sent == []


def test_local_auth_can_run_without_firebase(tmp_path):
    app = make_app(
        tmp_path,
        FIREBASE_AUTH_ENABLED=False,
        LOCAL_AUTH_ENABLED=True,
    )
    client = app.test_client()
    login = client.get("/login")
    assert login.status_code == 200
    html = login.get_data(as_text=True)
    assert 'action="/auth/login"' in html
    assert "Continue with Google" not in html

    token = csrf_from(client.get("/signup"))
    signup = client.post(
        "/signup",
        data={
            "csrf_token": token,
            "name": "River Stone",
            "email": "river@example.com",
            "password": PASSWORD,
            "confirm_password": PASSWORD,
        },
    )
    assert signup.status_code == 303
    assert client.get("/profile").status_code == 200
    assert client.get("/api/jobs").status_code == 200

    other = app.test_client()
    assert other.get("/").status_code == 302
    assert "/login" in other.get("/").headers["Location"]


def test_profile_orders_avatar_above_preferences_and_nav_promo_removed(tmp_path):
    app = make_app(tmp_path)
    make_user(app, "profile@example.com", "Profile User")
    client = logged_in_client(app, "profile@example.com")

    profile_html = client.get("/profile").get_data(as_text=True)
    avatar_index = profile_html.index('id="profile-avatar-title"')
    preferences_index = profile_html.index('id="profile-details-title"')
    assert avatar_index < preferences_index
    assert profile_html.index('class="avatar-card"') < preferences_index

    home_html = client.get("/").get_data(as_text=True)
    assert "Upgrade to Pro" not in home_html
    assert "Unlock more features" not in home_html
    assert "rail-promo" not in home_html
