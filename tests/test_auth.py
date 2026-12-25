from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta

import pytest

from app import _TokenRedactingFilter
from db import get_db
from services import accounts
from services.auth import safe_next_url
from services.passwords import (
    hash_password,
    validate_password,
    verify_password,
)
from tests.account_helpers import (
    DEFAULT_PASSWORD,
    csrf_for,
    csrf_from,
    extract_link,
    extract_token,
    get_users,
    login,
    logged_in_client,
    make_app,
    make_user,
    post_form,
    signup,
    token_query,
)

import routes.auth as auth_routes
import routes.profile as profile_routes


@pytest.fixture()
def sent_emails(monkeypatch):
    messages: list[dict[str, str]] = []

    def fake_send(to: str, subject: str, body: str) -> bool:
        messages.append({"to": to, "subject": subject, "body": body})
        return True

    monkeypatch.setattr(auth_routes, "send_email", fake_send)
    monkeypatch.setattr(profile_routes, "send_email", fake_send)
    return messages


def _error_text(response) -> str:
    html = response.get_data(as_text=True)
    match = re.search(r'<div class="form-notice form-notice--error"[^>]*>(.*?)</div>', html, re.S)
    assert match is not None, html[:800]
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", match.group(1))).strip()


def test_password_policy_and_argon2_hashing():
    assert validate_password("short") is not None
    assert "at least 10" in validate_password("short").lower()
    assert validate_password("password123") is not None
    assert "common" in validate_password("password123").lower()
    assert validate_password("alice-Secret-42!", email="alice@example.com") is not None
    assert validate_password("Navin-Secret-42!", name="Navin") is not None
    assert validate_password(" leading-space-123") is not None
    assert validate_password("Bluepeak-Trail-4821") is None

    hashed = hash_password(DEFAULT_PASSWORD)
    assert hashed != DEFAULT_PASSWORD
    assert hashed.startswith("$argon2id$")
    assert verify_password(hashed, DEFAULT_PASSWORD) is True
    assert verify_password(hashed, "wrong-password-123") is False
    assert verify_password("not-a-hash", DEFAULT_PASSWORD) is False


def test_signup_creates_first_admin_and_logs_in(tmp_path, sent_emails):
    app = make_app(tmp_path)
    client = app.test_client()

    page = client.get("/signup")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Create account" in html
    assert "first account" in html

    response = signup(
        client,
        email="Mina@Example.com",
        name="Mina",
        password=DEFAULT_PASSWORD,
    )
    assert response.status_code == 302
    assert response.headers["Location"].endswith("/")

    users = get_users(app)
    assert len(users) == 1
    user = users[0]
    assert user["email"] == "mina@example.com"
    assert user["name"] == "Mina"
    assert user["password_hash"].startswith("$argon2id$")
    assert DEFAULT_PASSWORD not in user["password_hash"]
    assert user["is_admin"] == 1
    assert user["email_verified_at"] is None

    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == "mina@example.com"
    assert extract_token(sent_emails[0]["body"])

    home = client.get("/")
    assert home.status_code == 200
    home_html = home.get_data(as_text=True)
    assert "Hello, Mina" in home_html
    assert "Verify your email address" in home_html
    assert "data-dismiss-verify" in home_html


def test_second_signup_is_not_admin_and_duplicate_message_is_generic(
    tmp_path, sent_emails
):
    app = make_app(tmp_path)
    first = app.test_client()
    assert signup(first, email="one@example.com", name="One").status_code == 302
    first.post("/logout", data={"csrf_token": csrf_for(first, "/profile")})
    second = app.test_client()
    assert signup(second, email="two@example.com", name="Two").status_code == 302

    users = get_users(app)
    by_email = {user["email"]: user for user in users}
    assert by_email["one@example.com"]["is_admin"] == 1
    assert by_email["two@example.com"]["is_admin"] == 0

    third = app.test_client()
    duplicate = signup(third, email="TWO@example.com", name="Copy")
    assert duplicate.status_code == 400
    message = _error_text(duplicate)
    assert "already" not in message.lower()
    assert "log in" not in message.lower()
    assert "@" not in message
    assert len(get_users(app)) == 2


def test_signup_validation_rejects_bad_input_without_creating_user(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    token = csrf_from(client.get("/signup"))

    bad_email = signup(
        client, email="not-an-email", name="Mina", token=token
    )
    assert bad_email.status_code == 400
    assert "valid email" in bad_email.get_data(as_text=True).lower()

    short = signup(
        client,
        email="mina@example.com",
        name="Mina",
        password="too-short",
        confirm="too-short",
        token=token,
    )
    assert short.status_code == 400
    assert "at least 10" in short.get_data(as_text=True).lower()

    mismatch = signup(
        client,
        email="mina@example.com",
        name="Mina",
        password=DEFAULT_PASSWORD,
        confirm="Different-Trail-4821",
        token=token,
    )
    assert mismatch.status_code == 400
    assert "Passwords do not match" in mismatch.get_data(as_text=True)
    assert get_users(app) == []


def test_login_errors_are_identical_for_unknown_email_and_wrong_password(tmp_path):
    app = make_app(tmp_path)
    make_user(app, "ava@example.com", "Ava")

    wrong = app.test_client()
    wrong_response = login(
        wrong, email="ava@example.com", password="Wrong-Password-4821"
    )
    unknown = app.test_client()
    unknown_response = login(
        unknown, email="nobody@example.com", password="Wrong-Password-4821"
    )

    assert wrong_response.status_code == 401
    assert unknown_response.status_code == 401
    assert _error_text(wrong_response) == "Incorrect email or password."
    assert _error_text(unknown_response) == "Incorrect email or password."
    assert "not found" not in wrong_response.get_data(as_text=True).lower()
    assert "does not exist" not in unknown_response.get_data(as_text=True).lower()


def test_login_logout_and_session_cookie_flags(tmp_path):
    app = make_app(tmp_path)
    make_user(app, "ava@example.com", "Ava")

    anonymous = app.test_client()
    response = anonymous.get("/")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    api = anonymous.get("/api/jobs")
    assert api.status_code == 401
    assert api.get_json()["error"] == "Authentication required."

    client = app.test_client()
    page = client.get("/login")
    cookie = page.headers.get("Set-Cookie", "")
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie

    success = login(client, email="ava@example.com", password=DEFAULT_PASSWORD)
    assert success.status_code == 302
    assert success.headers["Location"].endswith("/")
    home = client.get("/")
    assert home.status_code == 200
    assert "Hello, Ava" in home.get_data(as_text=True)

    profile_page = client.get("/profile")
    token = csrf_from(profile_page)
    blocked = client.post("/logout")
    assert blocked.status_code == 403
    assert client.get("/profile").status_code == 200

    logged_out = post_form(client, "/logout", {}, token)
    assert logged_out.status_code == 302
    assert "/login" in logged_out.headers["Location"]
    assert client.get("/api/jobs").status_code == 401


def test_secure_cookie_flag_outside_localhost(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    response = client.get(
        "/login", headers={"Host": "docs.example.com"}, base_url="http://docs.example.com"
    )
    assert response.status_code == 200
    cookie = response.headers.get("Set-Cookie", "")
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert "SameSite=Lax" in cookie


def test_unauthenticated_visitor_is_sent_to_signup_on_empty_database(tmp_path):
    app = make_app(tmp_path)
    client = app.test_client()
    response = client.get("/")
    assert response.status_code == 302
    assert "/signup" in response.headers["Location"]
    assert get_users(app) == []


def test_lockout_is_per_email_across_ips(tmp_path):
    app = make_app(
        tmp_path,
        LOCKOUT_THRESHOLD=3,
        LOCKOUT_WINDOW_MINUTES=15,
        LOCKOUT_MINUTES=15,
    )
    make_user(app, "locked@example.com", "Locked")
    make_user(app, "other@example.com", "Other")

    attacker_one = app.test_client()
    token = csrf_from(attacker_one.get("/login"))
    for _ in range(3):
        response = login(
            attacker_one,
            email="locked@example.com",
            password="Wrong-Password-4821",
            token=token,
            environ_base={"REMOTE_ADDR": "10.0.0.1"},
        )
        assert response.status_code == 401

    attacker_two = app.test_client()
    token_two = csrf_from(attacker_two.get("/login"))
    blocked = login(
        attacker_two,
        email="locked@example.com",
        password=DEFAULT_PASSWORD,
        token=token_two,
        environ_base={"REMOTE_ADDR": "10.0.0.2"},
    )
    assert blocked.status_code == 429
    assert "Too many attempts" in blocked.get_data(as_text=True)

    with app.app_context():
        rows = get_db().execute(
            "SELECT DISTINCT ip FROM login_failures WHERE email = ?",
            ("locked@example.com",),
        ).fetchall()
        assert [row["ip"] for row in rows] == ["10.0.0.1"]

    other = app.test_client()
    ok = login(other, email="other@example.com", password=DEFAULT_PASSWORD)
    assert ok.status_code == 302

    with app.app_context():
        accounts.clear_login_failures("locked@example.com")
    after_reset = app.test_client()
    ok = login(after_reset, email="locked@example.com", password=DEFAULT_PASSWORD)
    assert ok.status_code == 302


def test_login_rate_limit_returns_429(tmp_path):
    app = make_app(
        tmp_path,
        RATELIMIT_TESTING=True,
        RATELIMIT_STORAGE_URI="memory://",
        RATELIMIT_ENABLED=True,
        LOCKOUT_THRESHOLD=1000,
    )
    make_user(app, "user@example.com", "User")
    client = app.test_client()
    token = csrf_from(client.get("/login"))
    statuses = []
    for index in range(11):
        response = login(
            client,
            email=f"nobody{index}@example.com",
            password="Wrong-Password-4821",
            token=token,
            environ_base={"REMOTE_ADDR": "203.0.113.77"},
        )
        statuses.append(response.status_code)
    assert statuses[:10] == [401] * 10
    assert statuses[10] == 429


def test_login_rate_limit_is_also_limited_per_email(tmp_path):
    app = make_app(
        tmp_path,
        RATELIMIT_TESTING=True,
        RATELIMIT_STORAGE_URI="memory://",
        RATELIMIT_ENABLED=True,
        LOCKOUT_THRESHOLD=1000,
    )
    make_user(app, "target@example.com", "Target")
    client = app.test_client()
    token = csrf_from(client.get("/login"))
    statuses = []
    for index in range(6):
        response = login(
            client,
            email="target@example.com",
            password="Wrong-Password-4821",
            token=token,
            environ_base={"REMOTE_ADDR": f"198.51.100.{index + 1}"},
        )
        statuses.append(response.status_code)
    assert statuses[:5] == [401] * 5
    assert statuses[5] == 429


def test_reset_password_rate_limit(tmp_path):
    app = make_app(
        tmp_path,
        RATELIMIT_TESTING=True,
        RATELIMIT_STORAGE_URI="memory://",
        RATELIMIT_ENABLED=True,
    )
    client = app.test_client()
    token = csrf_from(client.get("/forgot-password"))
    statuses = []
    for _ in range(11):
        response = post_form(
            client,
            "/reset-password",
            {
                "token": "not-a-real-token",
                "password": "Copper-River-9042",
                "confirm_password": "Copper-River-9042",
            },
            token,
            environ_base={"REMOTE_ADDR": "203.0.113.80"},
        )
        statuses.append(response.status_code)
    assert statuses[:10] == [400] * 10
    assert statuses[10] == 429


def test_signup_and_forgot_password_rate_limits(tmp_path, sent_emails):
    app = make_app(
        tmp_path,
        RATELIMIT_TESTING=True,
        RATELIMIT_STORAGE_URI="memory://",
        RATELIMIT_ENABLED=True,
    )
    make_user(app, "exists@example.com", "Exists")

    signup_client = app.test_client()
    signup_token = csrf_from(signup_client.get("/signup"))
    signup_statuses = []
    for index in range(6):
        response = signup(
            signup_client,
            email=f"new{index}@example.com",
            name="New",
            password="short",
            confirm="short",
            token=signup_token,
            environ_base={"REMOTE_ADDR": "203.0.113.78"},
        )
        signup_statuses.append(response.status_code)
    assert signup_statuses[:5] == [400] * 5
    assert signup_statuses[5] == 429

    forgot_client = app.test_client()
    forgot_token = csrf_from(forgot_client.get("/forgot-password"))
    forgot_statuses = []
    for _ in range(4):
        response = post_form(
            forgot_client,
            "/forgot-password",
            {"email": "exists@example.com"},
            forgot_token,
            environ_base={"REMOTE_ADDR": "203.0.113.79"},
        )
        forgot_statuses.append(response.status_code)
    assert forgot_statuses[:3] == [200] * 3
    assert forgot_statuses[3] == 429
    assert len(sent_emails) == 3


def test_forgot_password_does_not_reveal_whether_email_exists(tmp_path, sent_emails):
    app = make_app(tmp_path)
    make_user(app, "exists@example.com", "Exists")

    existing_client = app.test_client()
    existing = post_form(
        existing_client,
        "/forgot-password",
        {"email": "exists@example.com"},
        csrf_from(existing_client.get("/forgot-password")),
    )
    unknown_client = app.test_client()
    unknown = post_form(
        unknown_client,
        "/forgot-password",
        {"email": "missing@example.com"},
        csrf_from(unknown_client.get("/forgot-password")),
    )
    assert existing.status_code == 200
    assert unknown.status_code == 200
    assert "If an account exists" in existing.get_data(as_text=True)
    assert "If an account exists" in unknown.get_data(as_text=True)
    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == "exists@example.com"


def test_reset_token_is_single_use_and_stored_hashed(tmp_path, sent_emails):
    app = make_app(tmp_path)
    user = make_user(app, "ava@example.com", "Ava")

    client = app.test_client()
    token_page = csrf_from(client.get("/forgot-password"))
    response = post_form(
        client,
        "/forgot-password",
        {"email": "ava@example.com"},
        token_page,
    )
    assert response.status_code == 200
    assert len(sent_emails) == 1
    link = extract_link(sent_emails[0]["body"])
    reset_token = token_query(link)["token"][0]

    with app.app_context():
        row = get_db().execute(
            "SELECT token_hash, used_at FROM email_tokens WHERE user_id = ?",
            (user["id"],),
        ).fetchone()
        assert row["token_hash"] != reset_token
        assert len(row["token_hash"]) == 64

    reset_client = app.test_client()
    reset_page = reset_client.get(f"/reset-password?token={reset_token}")
    assert reset_page.status_code == 200
    csrf = csrf_from(reset_page)
    new_password = "Copper-River-9042"
    updated = post_form(
        reset_client,
        "/reset-password",
        {
            "token": reset_token,
            "password": new_password,
            "confirm_password": new_password,
        },
        csrf,
    )
    assert updated.status_code == 302
    assert "/login" in updated.headers["Location"]

    with app.app_context():
        row = accounts.get_user_by_id(user["id"])
        assert verify_password(row["password_hash"], new_password)
        assert not verify_password(row["password_hash"], DEFAULT_PASSWORD)

    reused = reset_client.get(f"/reset-password?token={reset_token}")
    assert reused.status_code == 400
    assert "invalid or has expired" in reused.get_data(as_text=True).lower()

    replay = app.test_client()
    replay_token = csrf_from(replay.get("/forgot-password"))
    second = post_form(
        replay,
        "/forgot-password",
        {"email": "ava@example.com"},
        replay_token,
    )
    assert second.status_code == 200
    old_login = app.test_client()
    assert (
        login(old_login, email="ava@example.com", password=DEFAULT_PASSWORD).status_code
        == 401
    )
    new_login = app.test_client()
    assert (
        login(new_login, email="ava@example.com", password=new_password).status_code
        == 302
    )


def test_reset_token_expiry_and_replacement(tmp_path, sent_emails):
    app = make_app(tmp_path)
    user = make_user(app, "exp@example.com", "Exp")

    client = app.test_client()
    csrf = csrf_from(client.get("/forgot-password"))
    post_form(client, "/forgot-password", {"email": "exp@example.com"}, csrf)
    first_token = extract_token(sent_emails[-1]["body"])

    client = app.test_client()
    csrf = csrf_from(client.get("/forgot-password"))
    post_form(client, "/forgot-password", {"email": "exp@example.com"}, csrf)
    second_token = extract_token(sent_emails[-1]["body"])
    assert first_token != second_token

    old = app.test_client().get(f"/reset-password?token={first_token}")
    assert old.status_code == 400

    with app.app_context():
        past = (datetime.now() - timedelta(minutes=5)).isoformat(timespec="seconds")
        get_db().execute(
            "UPDATE email_tokens SET expires_at = ? WHERE user_id = ?",
            (past, user["id"]),
        )
        get_db().commit()

    expired = app.test_client().get(f"/reset-password?token={second_token}")
    assert expired.status_code == 400
    with app.app_context():
        assert accounts.peek_email_token(second_token, "reset") is None


def test_password_reset_signs_out_other_sessions(tmp_path, sent_emails):
    app = make_app(tmp_path)
    make_user(app, "sessions@example.com", "Sessions")
    old_session = logged_in_client(app, "sessions@example.com")
    assert old_session.get("/").status_code == 200

    resetter = app.test_client()
    csrf = csrf_from(resetter.get("/forgot-password"))
    post_form(resetter, "/forgot-password", {"email": "sessions@example.com"}, csrf)
    token = extract_token(sent_emails[-1]["body"])
    page = resetter.get(f"/reset-password?token={token}")
    new_password = "Copper-River-9042"
    response = post_form(
        resetter,
        "/reset-password",
        {"token": token, "password": new_password, "confirm_password": new_password},
        csrf_from(page),
    )
    assert response.status_code == 302

    assert old_session.get("/api/jobs").status_code == 401
    assert old_session.get("/").status_code == 302


def test_safe_next_url_blocks_open_redirects():
    assert safe_next_url("/history") == "/history"
    assert safe_next_url("/jobs/abc?x=1") == "/jobs/abc?x=1"
    assert safe_next_url("") == ""
    for bad in (
        "https://evil.example/",
        "http://evil.example",
        "//evil.example/path",
        "/\\evil.example",
        "javascript:alert(1)",
        "history",
        "/path\r\nSet-Cookie: x=1",
    ):
        assert safe_next_url(bad) == "", bad


def test_login_and_signup_ignore_offsite_next(tmp_path, sent_emails):
    app = make_app(tmp_path)
    make_user(app, "redir@example.com", "Redir")

    client = app.test_client()
    login_response = login(
        client,
        email="redir@example.com",
        password=DEFAULT_PASSWORD,
        next_target="https://evil.example/steal",
    )
    assert login_response.status_code == 302
    assert login_response.headers["Location"].endswith("/")
    assert "evil.example" not in login_response.headers["Location"]

    safe_client = app.test_client()
    safe_response = login(
        safe_client,
        email="redir@example.com",
        password=DEFAULT_PASSWORD,
        next_target="/history",
    )
    assert safe_response.status_code == 302
    assert safe_response.headers["Location"].endswith("/history")

    fresh = app.test_client()
    signup_response = signup(
        fresh,
        email="new@example.com",
        name="New",
        next_target="//evil.example",
    )
    assert signup_response.status_code == 302
    assert signup_response.headers["Location"].endswith("/")


def test_email_verification_token_is_single_use(tmp_path, sent_emails):
    app = make_app(tmp_path)
    client = app.test_client()
    assert signup(client, email="verify@example.com", name="Verify").status_code == 302
    link = extract_link(sent_emails[-1]["body"])
    token = token_query(link)["token"][0]

    page = client.get(f"/verify-email?token={token}")
    assert page.status_code == 200
    assert "Verify email" in page.get_data(as_text=True)
    csrf = csrf_from(page)
    confirmed = post_form(client, "/verify-email", {"token": token}, csrf)
    assert confirmed.status_code == 302
    assert "/profile" in confirmed.headers["Location"]
    assert "verified=1" in confirmed.headers["Location"]

    users = get_users(app)
    assert users[0]["email_verified_at"] is not None

    replay = client.get(f"/verify-email?token={token}")
    assert replay.status_code == 200
    assert "invalid or has expired" in replay.get_data(as_text=True).lower()
    replay_post = post_form(client, "/verify-email", {"token": token}, csrf)
    assert replay_post.status_code == 400


def test_resend_verification_invalidates_old_token(tmp_path, sent_emails):
    app = make_app(tmp_path)
    client = app.test_client()
    assert signup(client, email="resend@example.com", name="Resend").status_code == 302
    first_token = extract_token(sent_emails[-1]["body"])
    csrf = csrf_for(client, "/profile")

    response = post_form(client, "/verify-email/resend", {}, csrf)
    assert response.status_code == 302
    assert "verification_sent=1" in response.headers["Location"]
    assert len(sent_emails) == 2
    second_token = extract_token(sent_emails[-1]["body"])
    assert first_token != second_token

    with app.app_context():
        assert accounts.peek_email_token(first_token, "verify") is None
        assert accounts.peek_email_token(second_token, "verify") is not None
    # The old link is no longer accepted.
    assert client.get(f"/verify-email?token={first_token}").status_code == 200
    assert "invalid or has expired" in client.get(
        f"/verify-email?token={first_token}"
    ).get_data(as_text=True).lower()


def test_change_email_requires_confirmation(tmp_path, sent_emails):
    app = make_app(tmp_path)
    make_user(app, "old@example.com", "Old", email_verified=False)
    other = make_user(app, "taken@example.com", "Taken")
    client = logged_in_client(app, "old@example.com")
    csrf = csrf_for(client, "/profile")

    wrong_password = post_form(
        client,
        "/profile/email",
        {"new_email": "new@example.com", "current_password": "Wrong-Password-4821"},
        csrf,
    )
    assert wrong_password.status_code == 400
    assert "Current password is incorrect" in wrong_password.get_data(as_text=True)

    taken = post_form(
        client,
        "/profile/email",
        {"new_email": other["email"], "current_password": DEFAULT_PASSWORD},
        csrf,
    )
    assert taken.status_code == 400
    assert "cannot be used" in taken.get_data(as_text=True).lower()

    requested = post_form(
        client,
        "/profile/email",
        {"new_email": "new@example.com", "current_password": DEFAULT_PASSWORD},
        csrf,
    )
    assert requested.status_code == 302
    assert "email_pending=1" in requested.headers["Location"]
    assert len(sent_emails) == 1
    assert sent_emails[0]["to"] == "new@example.com"
    token = extract_token(sent_emails[0]["body"])

    with app.app_context():
        row = accounts.get_user_by_email("old@example.com")
        assert row["email"] == "old@example.com"
        assert row["pending_email"] == "new@example.com"

    verify_page = client.get(f"/verify-email?token={token}")
    assert verify_page.status_code == 200
    confirmed = post_form(
        client, "/verify-email", {"token": token}, csrf_from(verify_page)
    )
    assert confirmed.status_code == 302
    assert "email_changed=1" in confirmed.headers["Location"]

    with app.app_context():
        old_row = accounts.get_user_by_email("old@example.com")
        new_row = accounts.get_user_by_email("new@example.com")
        assert old_row is None
        assert new_row is not None
        assert new_row["pending_email"] is None
        assert new_row["email_verified_at"] is not None

    # The existing session stays valid after confirming the new address.
    assert client.get("/profile").status_code == 200
    old_login = app.test_client()
    assert (
        login(old_login, email="old@example.com", password=DEFAULT_PASSWORD).status_code
        == 401
    )
    new_login = app.test_client()
    assert (
        login(new_login, email="new@example.com", password=DEFAULT_PASSWORD).status_code
        == 302
    )


def test_email_verification_banner_respects_required_setting(tmp_path):
    app = make_app(tmp_path, REQUIRE_EMAIL_VERIFICATION=True)
    make_user(app, "banner@example.com", "Banner", email_verified=False)
    client = logged_in_client(app, "banner@example.com")
    html = client.get("/").get_data(as_text=True)
    assert "Verify your email address" in html
    assert 'data-dismissible="false"' in html
    assert "data-dismiss-verify" not in html


def test_csrf_is_required_on_auth_and_profile_forms(tmp_path, sent_emails):
    app = make_app(tmp_path)
    make_user(app, "csrf@example.com", "Csrf")

    anonymous = app.test_client()
    assert anonymous.post(
        "/signup",
        data={
            "name": "No Token",
            "email": "no@example.com",
            "password": DEFAULT_PASSWORD,
            "confirm_password": DEFAULT_PASSWORD,
        },
    ).status_code == 403
    assert anonymous.post(
        "/login",
        data={"email": "csrf@example.com", "password": DEFAULT_PASSWORD},
    ).status_code == 403
    assert anonymous.post(
        "/forgot-password", data={"email": "csrf@example.com"}
    ).status_code == 403

    # Establish a session token first.
    client = logged_in_client(app, "csrf@example.com")
    assert client.post(
        "/profile/update", data={"name": "Hacked"}
    ).status_code == 403
    assert client.post(
        "/profile/password",
        data={
            "current_password": DEFAULT_PASSWORD,
            "new_password": "Copper-River-9042",
            "confirm_password": "Copper-River-9042",
        },
    ).status_code == 403
    assert client.post(
        "/profile/email",
        data={"new_email": "x@example.com", "current_password": DEFAULT_PASSWORD},
    ).status_code == 403
    assert client.post(
        "/profile/avatar/delete"
    ).status_code == 403
    assert client.post(
        "/profile/delete", data={"password": DEFAULT_PASSWORD}
    ).status_code == 403
    assert client.post("/logout").status_code == 403

    # The account is untouched.
    with app.app_context():
        row = accounts.get_user_by_email("csrf@example.com")
        assert row is not None
        assert row["name"] == "Csrf"
        assert verify_password(row["password_hash"], DEFAULT_PASSWORD)


def test_dev_email_links_print_locally_but_never_on_render(
    tmp_path, monkeypatch, capsys
):
    from services.mail import send_email

    app = make_app(tmp_path, DEV_EMAIL_LINKS=True)
    with app.app_context():
        assert send_email(
            "to@example.com", "Subject", "Secret link https://example.test/reset"
        )
    assert "Secret link" in capsys.readouterr().out

    monkeypatch.setenv("RENDER", "true")
    render_app = make_app(
        tmp_path / "render",
        SITE_PASSWORD="secret-pass",
        DEV_EMAIL_LINKS=True,
    )
    with render_app.app_context():
        assert render_app.config["DEV_EMAIL_LINKS"] is False
        assert not send_email(
            "to@example.com", "Subject", "Secret link https://example.test/reset"
        )
    assert capsys.readouterr().out == ""


def test_token_redacting_log_filter_removes_tokens():
    log_filter = _TokenRedactingFilter()
    for message, secret in (
        (
            'GET /reset-password?token=SECRET-TOKEN-123 HTTP/1.1" 200',
            "SECRET-TOKEN-123",
        ),
        (
            'GET /verify-email?foo=1&token=SECRET-TOKEN-456 HTTP/1.1" 200',
            "SECRET-TOKEN-456",
        ),
    ):
        record = logging.LogRecord(
            "werkzeug", logging.INFO, __file__, 1, message, (), None
        )
        assert log_filter.filter(record) is True
        rendered = record.getMessage()
        assert secret not in rendered
        assert "[redacted]" in rendered
