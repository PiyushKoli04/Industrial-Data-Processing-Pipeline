from __future__ import annotations

import io
import re
import threading
import time

import pytest
from PIL import Image

from db import create_job, get_db, get_job
from routes import profile as profile_routes
from services import accounts
from services.cleanup import delete_job_files
from services.passwords import verify_password
from services.profile import (
    AVATAR_SIZE,
    MAX_LOW_CONFIDENCE,
    MIN_LOW_CONFIDENCE,
    avatar_file,
    deletion_summary,
)
from services.templates_store import get_saved_template, save_schema_template
from services.verified_records import (
    create_verified_record,
    list_verified_records,
)
from tests.account_helpers import (
    DEFAULT_PASSWORD,
    csrf_for,
    csrf_header,
    csrf_from,
    get_users,
    login,
    logged_in_client,
    make_app,
    make_user,
    post_form,
)
from tests.phase2_fixtures import custom_schema

import routes.auth as auth_routes
import routes.profile as profile_module


@pytest.fixture()
def sent_emails(monkeypatch):
    messages: list[dict[str, str]] = []

    def fake_send(to: str, subject: str, body: str) -> bool:
        messages.append({"to": to, "subject": subject, "body": body})
        return True

    monkeypatch.setattr(auth_routes, "send_email", fake_send)
    monkeypatch.setattr(profile_module, "send_email", fake_send)
    return messages


def _png_bytes(size=(64, 64), color=(200, 60, 40)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format="PNG")
    return buffer.getvalue()


def _jpeg_with_exif() -> bytes:
    image = Image.new("RGB", (48, 32), (10, 150, 220))
    exif = image.getexif()
    exif[0x010E] = "Private description"
    exif[0x013B] = "Secret Photographer"
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", exif=exif.tobytes())
    return buffer.getvalue()


def _webp_bytes() -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (40, 40), (40, 180, 90)).save(buffer, format="WEBP")
    return buffer.getvalue()


def _upload_avatar(client, token, raw, filename="avatar.png", content_type="image/png"):
    return client.post(
        "/profile/avatar",
        data={
            "csrf_token": token,
            "avatar": (io.BytesIO(raw), filename),
        },
        content_type="multipart/form-data",
    )


def test_profile_update_validation_and_preferences(tmp_path):
    app = make_app(tmp_path)
    user = make_user(app, "prefs@example.com", "Prefs")
    other = make_user(app, "other@example.com", "Other")
    with app.app_context():
        own_template = save_schema_template(
            "My Template", custom_schema(), user_id=user["id"]
        )
        other_template = save_schema_template(
            "Other Template", custom_schema(), user_id=other["id"]
        )
    client = logged_in_client(app, "prefs@example.com")
    token = csrf_for(client, "/profile")

    def update(**fields):
        payload = {
            "name": "Prefs",
            "default_template_id": "",
            "low_confidence_threshold": "0.75",
            "retention_days": "",
        }
        payload.update(fields)
        return post_form(client, "/profile/update", payload, token)

    assert update(name="   ").status_code == 400
    assert "Enter your name." in update(name="   ").get_data(as_text=True)

    for bad in ("0.49", "0.96"):
        response = update(low_confidence_threshold=bad)
        assert response.status_code == 400
        assert "Choose a threshold between 0.50 and 0.95." in response.get_data(
            as_text=True
        )
    assert update(low_confidence_threshold="abc").status_code == 400

    for bad in ("91", "-1"):
        response = update(retention_days=bad)
        assert response.status_code == 400
        assert "Choose between 1 and 90 days" in response.get_data(as_text=True)
    assert "Enter a whole number of days." in update(
        retention_days="abc"
    ).get_data(as_text=True)

    bad_template = update(default_template_id=other_template["id"])
    assert bad_template.status_code == 400
    assert "Choose one of your saved templates." in bad_template.get_data(
        as_text=True
    )

    saved = update(
        name="  Prefs   Updated ",
        default_template_id=own_template["id"],
        low_confidence_threshold="0.50",
        retention_days="30",
    )
    assert saved.status_code == 302
    with app.app_context():
        row = accounts.get_user_by_id(user["id"])
        assert row["name"] == "Prefs Updated"
        assert row["default_template_id"] == own_template["id"]
        assert row["low_confidence_threshold"] == 0.50
        assert row["retention_days"] == 30

    upper = update(low_confidence_threshold="0.95", retention_days="1")
    assert upper.status_code == 302
    with app.app_context():
        row = accounts.get_user_by_id(user["id"])
        assert row["low_confidence_threshold"] == 0.95
        assert row["retention_days"] == 1

    cleared = update(retention_days="0")
    assert cleared.status_code == 302
    with app.app_context():
        row = accounts.get_user_by_id(user["id"])
        assert row["retention_days"] is None
        assert row["default_template_id"] is None

    assert MIN_LOW_CONFIDENCE == 0.50
    assert MAX_LOW_CONFIDENCE == 0.95


def test_low_confidence_threshold_is_used_for_validations_and_profile_saved(tmp_path):
    app = make_app(tmp_path)
    make_user(app, "threshold@example.com", "Threshold")
    client = logged_in_client(app, "threshold@example.com")
    token = csrf_for(client, "/profile")
    response = post_form(
        client,
        "/profile/update",
        {
            "name": "Threshold",
            "default_template_id": "",
            "low_confidence_threshold": "0.88",
            "retention_days": "",
        },
        token,
    )
    assert response.status_code == 302
    page = client.get(response.headers["Location"]).get_data(as_text=True)
    assert "Profile updated." in page
    assert 'value="0.88"' in page


def test_avatar_upload_serves_safe_png_and_can_be_removed(tmp_path):
    app = make_app(tmp_path)
    user = make_user(app, "avatar@example.com", "Avatar")
    other = make_user(app, "noavatar@example.com", "NoAvatar")
    client = logged_in_client(app, "avatar@example.com")
    token = csrf_for(client, "/profile")

    assert client.get("/profile/avatar").status_code == 404

    # PNG accepted.
    response = _upload_avatar(client, token, _png_bytes())
    assert response.status_code == 302
    assert "avatar_saved=1" in response.headers["Location"]
    with app.app_context():
        row = accounts.get_user_by_id(user["id"])
        assert row["avatar_filename"] == f"{user['id']}.png"
        avatar_path = avatar_file(app.config["DATA_DIR"], row["avatar_filename"])
        assert avatar_path is not None and avatar_path.is_file()
        with Image.open(avatar_path) as stored:
            assert stored.format == "PNG"
            assert stored.size == (64, 64)

    served = client.get("/profile/avatar")
    assert served.status_code == 200
    assert served.mimetype == "image/png"
    assert served.headers["Cache-Control"] == "private, no-store"
    assert served.data.startswith(b"\x89PNG\r\n\x1a\n")
    served.close()

    # Another signed-in user only ever serves their own (missing) avatar.
    other_client = logged_in_client(app, "noavatar@example.com")
    assert other_client.get("/profile/avatar").status_code == 404

    # JPEG with EXIF is re-encoded to PNG without metadata.
    response = _upload_avatar(
        client,
        token,
        _jpeg_with_exif(),
        filename="photo.jpg",
        content_type="image/jpeg",
    )
    assert response.status_code == 302
    with app.app_context():
        avatar_path = avatar_file(
            app.config["DATA_DIR"],
            accounts.get_user_by_id(user["id"])["avatar_filename"],
        )
        stored_bytes = avatar_path.read_bytes()
        assert b"Secret Photographer" not in stored_bytes
        assert b"Private description" not in stored_bytes
        with Image.open(avatar_path) as stored:
            assert stored.format == "PNG"
            assert stored.size == (48, 32)
            assert not stored.info.get("exif")

    # WebP accepted.
    response = _upload_avatar(
        client,
        token,
        _webp_bytes(),
        filename="photo.webp",
        content_type="image/webp",
    )
    assert response.status_code == 302
    with Image.open(served_path(app, user["id"])) as stored:
        assert stored.format == "PNG"
        assert stored.size == (40, 40)

    # Oversized images are resized to the avatar bound.
    large = _png_bytes(size=(1024, 1024))
    response = _upload_avatar(client, token, large)
    assert response.status_code == 302
    with Image.open(served_path(app, user["id"])) as stored:
        assert max(stored.size) <= AVATAR_SIZE

    removed = post_form(client, "/profile/avatar/delete", {}, token)
    assert removed.status_code == 302
    assert "avatar_removed=1" in removed.headers["Location"]
    with app.app_context():
        assert accounts.get_user_by_id(user["id"])["avatar_filename"] is None
        assert avatar_path is not None
        assert not avatar_path.is_file()
    assert client.get("/profile/avatar").status_code == 404

    # Avatar upload is CSRF protected.
    blocked = _upload_avatar(client, "not-a-token", _png_bytes())
    assert blocked.status_code == 403


def served_path(app, user_id):
    with app.app_context():
        row = accounts.get_user_by_id(user_id)
        path = avatar_file(app.config["DATA_DIR"], row["avatar_filename"])
        assert path is not None
        return path


def test_avatar_rejects_invalid_oversized_and_unsupported_files(tmp_path):
    app = make_app(tmp_path, AVATAR_MAX_KB=1)
    make_user(app, "badavatar@example.com", "BadAvatar")
    client = logged_in_client(app, "badavatar@example.com")
    token = csrf_for(client, "/profile")

    # Size is checked before decoding.
    oversized = _upload_avatar(client, token, b"x" * 2048)
    assert oversized.status_code == 400
    assert "Avatar must be 1 KB or smaller." in oversized.get_data(as_text=True)

    empty = _upload_avatar(client, token, b"")
    assert empty.status_code == 400
    assert "The image file is empty." in empty.get_data(as_text=True)

    invalid = _upload_avatar(client, token, b"not an image at all")
    assert invalid.status_code == 400
    assert "The file is not a valid image." in invalid.get_data(as_text=True)

    gif_buffer = io.BytesIO()
    Image.new("RGB", (10, 10), (1, 2, 3)).save(gif_buffer, format="GIF")
    gif = _upload_avatar(
        client, token, gif_buffer.getvalue(), filename="a.gif", content_type="image/gif"
    )
    assert gif.status_code == 400
    assert "Upload a PNG, JPG or WebP image." in gif.get_data(as_text=True)


def test_avatar_labels_large_limit_as_mb(tmp_path):
    app = make_app(tmp_path, AVATAR_MAX_KB=2048, MAX_UPLOAD_MB=8)
    make_user(app, "bigavatar@example.com", "BigAvatar")
    client = logged_in_client(app, "bigavatar@example.com")
    token = csrf_for(client, "/profile")
    oversized = _upload_avatar(client, token, b"x" * (2048 * 1024 + 1))
    assert oversized.status_code == 400
    assert "Avatar must be 2 MB or smaller." in oversized.get_data(as_text=True)


def test_change_password_requires_current_and_signs_out_other_sessions(tmp_path):
    app = make_app(tmp_path)
    user = make_user(app, "pw@example.com", "Pw")
    client = logged_in_client(app, "pw@example.com")
    other_session = logged_in_client(app, "pw@example.com")
    token = csrf_for(client, "/profile")

    wrong = post_form(
        client,
        "/profile/password",
        {
            "current_password": "Wrong-Password-4821",
            "new_password": "Copper-River-9042",
            "confirm_password": "Copper-River-9042",
        },
        token,
    )
    assert wrong.status_code == 400
    assert "Current password is incorrect." in wrong.get_data(as_text=True)

    weak = post_form(
        client,
        "/profile/password",
        {
            "current_password": DEFAULT_PASSWORD,
            "new_password": "short",
            "confirm_password": "short",
        },
        token,
    )
    assert weak.status_code == 400
    assert "at least 10" in weak.get_data(as_text=True).lower()

    mismatch = post_form(
        client,
        "/profile/password",
        {
            "current_password": DEFAULT_PASSWORD,
            "new_password": "Copper-River-9042",
            "confirm_password": "Silver-River-9042",
        },
        token,
    )
    assert mismatch.status_code == 400
    assert "Passwords do not match." in mismatch.get_data(as_text=True)

    changed = post_form(
        client,
        "/profile/password",
        {
            "current_password": DEFAULT_PASSWORD,
            "new_password": "Copper-River-9042",
            "confirm_password": "Copper-River-9042",
        },
        token,
    )
    assert changed.status_code == 302
    assert "password_changed=1" in changed.headers["Location"]

    with app.app_context():
        row = accounts.get_user_by_id(user["id"])
        assert row["auth_version"] == 2
        assert verify_password(row["password_hash"], "Copper-River-9042")
        assert not verify_password(row["password_hash"], DEFAULT_PASSWORD)

    # The session that changed the password stays signed in; others do not.
    assert client.get("/profile").status_code == 200
    assert other_session.get("/api/jobs").status_code == 401
    assert other_session.get("/profile").status_code == 302

    old_login = app.test_client()
    assert (
        login(old_login, email="pw@example.com", password=DEFAULT_PASSWORD).status_code
        == 401
    )
    new_login = app.test_client()
    assert (
        login(new_login, email="pw@example.com", password="Copper-River-9042").status_code
        == 302
    )


def test_change_email_race_with_taken_address_fails_cleanly(tmp_path, sent_emails):
    app = make_app(tmp_path)
    user = make_user(app, "race@example.com", "Race", email_verified=False)
    client = logged_in_client(app, "race@example.com")
    csrf = csrf_for(client, "/profile")

    requested = post_form(
        client,
        "/profile/email",
        {"new_email": "claimed@example.com", "current_password": DEFAULT_PASSWORD},
        csrf,
    )
    assert requested.status_code == 302
    assert len(sent_emails) == 1
    token = re.search(r"token=([A-Za-z0-9_\-]+)", sent_emails[0]["body"]).group(1)

    # Another account takes the address before the link is opened.
    make_user(app, "claimed@example.com", "Claimed")

    verify_page = client.get(f"/verify-email?token={token}")
    assert verify_page.status_code == 200
    confirmed = post_form(
        client, "/verify-email", {"token": token}, csrf_from(verify_page)
    )
    assert confirmed.status_code == 400
    assert "That email address cannot be used." in confirmed.get_data(as_text=True)

    with app.app_context():
        row = accounts.get_user_by_id(user["id"])
        assert row["email"] == "race@example.com"
        assert row["pending_email"] is None
        assert accounts.get_user_by_email("claimed@example.com")["name"] == "Claimed"


def _seed_owned_artifacts(app, user_id: str, job_id: str):
    paths = app.config["PATHS"]
    upload_dir = paths["uploads"] / job_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "source.pdf").write_bytes(b"%PDF-1.4\n")
    pages_dir = paths["pages"] / job_id
    pages_dir.mkdir(parents=True, exist_ok=True)
    (pages_dir / "page-001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    (paths["results"] / f"{job_id}.json").write_text("{}", encoding="utf-8")
    (paths["results"] / f"{job_id}.meta.json").write_text("{}", encoding="utf-8")
    (paths["exports"] / f"{job_id}.xlsx").write_bytes(b"export")
    (paths["exports"] / f"batch_{job_id}.xlsx").write_bytes(b"batch")


def _set_login_cookie_remember(client, response):
    return response.headers.getlist("Set-Cookie")


def test_delete_account_requires_password_shows_summary_and_removes_everything(
    tmp_path,
):
    app = make_app(tmp_path)
    alice = make_user(app, "alice@example.com", "Alice", is_admin=True)
    bob = make_user(app, "bob@example.com", "Bob")
    alice_job = "a" * 32
    bob_job = "b" * 32
    with app.app_context():
        create_job(alice_job, "alice.pdf", "pdf", stored_name="source.pdf", user_id=alice["id"])
        create_job(bob_job, "bob.pdf", "pdf", stored_name="source.pdf", user_id=bob["id"])
        alice_template = save_schema_template(
            "Alice Template", custom_schema(), user_id=alice["id"]
        )
        bob_template = save_schema_template(
            "Bob Template", custom_schema(), user_id=bob["id"]
        )
        alice_record = create_verified_record(
            app.config["DATA_DIR"],
            document_type="invoice",
            field_key="total",
            value="111.00",
            user_id=alice["id"],
        )
        bob_record = create_verified_record(
            app.config["DATA_DIR"],
            document_type="invoice",
            field_key="total",
            value="222.00",
            user_id=bob["id"],
        )
        accounts.create_email_token(alice["id"], "verify", 60)
        accounts.record_login_failure("alice@example.com", "10.0.0.1")

    _seed_owned_artifacts(app, alice["id"], alice_job)
    _seed_owned_artifacts(app, bob["id"], bob_job)

    client = logged_in_client(app, "alice@example.com")
    token = csrf_for(client, "/profile")
    avatar_upload = _upload_avatar(client, token, _png_bytes())
    assert avatar_upload.status_code == 302
    with app.app_context():
        avatar_path = avatar_file(
            app.config["DATA_DIR"],
            accounts.get_user_by_id(alice["id"])["avatar_filename"],
        )

        summary = deletion_summary(alice["id"])
        assert summary == {
            "exists": True,
            "jobs": 1,
            "templates": 1,
            "files": 6,
            "exports": 2,
            "verified_records": 1,
            "avatar": True,
        }

    profile_html = client.get("/profile").get_data(as_text=True)
    assert "<dt>Documents</dt><dd>1</dd>" in profile_html
    assert "<dt>Stored files and exports</dt><dd>6</dd>" in profile_html
    assert "<dt>Saved templates</dt><dd>1</dd>" in profile_html
    assert "<dt>Verified records</dt><dd>1</dd>" in profile_html
    assert "<dt>Profile photo</dt><dd>Yes</dd>" in profile_html

    wrong = post_form(
        client, "/profile/delete", {"password": "Wrong-Password-4821"}, token
    )
    assert wrong.status_code == 400
    assert "Password is incorrect." in wrong.get_data(as_text=True)
    with app.app_context():
        assert accounts.get_user_by_id(alice["id"]) is not None

    deleted = post_form(
        client, "/profile/delete", {"password": DEFAULT_PASSWORD}, token
    )
    assert deleted.status_code == 302
    assert "/login" in deleted.headers["Location"]
    assert "deleted=1" in deleted.headers["Location"]
    assert client.get("/api/jobs").status_code == 401
    notice = client.get("/login?deleted=1").get_data(as_text=True)
    assert "Your account and its documents have been deleted." in notice

    with app.app_context():
        assert accounts.get_user_by_id(alice["id"]) is None
        assert get_job(alice_job) is None
        assert get_job(bob_job) is not None
        assert get_saved_template(alice_template["id"], user_id=alice["id"]) is None
        assert get_saved_template(bob_template["id"], user_id=bob["id"]) is not None
        alice_records = list_verified_records(
            app.config["DATA_DIR"], user_id=alice["id"]
        )
        bob_records = list_verified_records(
            app.config["DATA_DIR"], user_id=bob["id"]
        )
        assert alice_records == []
        assert [record.id for record in bob_records] == [bob_record.id]
        db = get_db()
        assert (
            db.execute(
                "SELECT COUNT(*) FROM email_tokens WHERE user_id = ?", (alice["id"],)
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM login_failures WHERE email = ?",
                ("alice@example.com",),
            ).fetchone()[0]
            == 0
        )

    paths = app.config["PATHS"]
    assert not (paths["uploads"] / alice_job).exists()
    assert not (paths["pages"] / alice_job).exists()
    assert not (paths["results"] / f"{alice_job}.json").exists()
    assert not (paths["results"] / f"{alice_job}.meta.json").exists()
    assert not (paths["exports"] / f"{alice_job}.xlsx").exists()
    assert not (paths["exports"] / f"batch_{alice_job}.xlsx").exists()
    assert avatar_path is not None and not avatar_path.is_file()
    # Bob's data is untouched.
    assert (paths["uploads"] / bob_job / "source.pdf").is_file()
    assert (paths["results"] / f"{bob_job}.json").is_file()
    assert (paths["exports"] / f"batch_{bob_job}.xlsx").is_file()
    assert bob_record.id


class _FakeFuture:
    def __init__(self, cancel_result: bool):
        self.cancel_result = cancel_result
        self.cancel_calls = 0

    def cancel(self) -> bool:
        self.cancel_calls += 1
        return self.cancel_result


def test_account_deletion_cancels_queued_job(tmp_path):
    from services import runner

    app = make_app(tmp_path)
    alice = make_user(app, "queued@example.com", "Queued")
    job_id = "c" * 32
    with app.app_context():
        create_job(job_id, "queued.pdf", "pdf", stored_name="source.pdf", user_id=alice["id"])
    _seed_owned_artifacts(app, alice["id"], job_id)

    future = _FakeFuture(cancel_result=True)
    with runner._active_lock:
        runner._active.add(job_id)
        runner._futures[job_id] = future
    try:
        client = logged_in_client(app, "queued@example.com")
        token = csrf_for(client, "/profile")
        response = post_form(
            client, "/profile/delete", {"password": DEFAULT_PASSWORD}, token
        )
        assert response.status_code == 302
        assert future.cancel_calls == 1
    finally:
        with runner._active_lock:
            runner._active.discard(job_id)
            runner._futures.pop(job_id, None)

    with app.app_context():
        assert accounts.get_user_by_id(alice["id"]) is None
        assert get_job(job_id) is None
    assert not (app.config["PATHS"]["uploads"] / job_id).exists()


def test_account_deletion_waits_for_running_job(tmp_path):
    from services import runner

    app = make_app(tmp_path, ACCOUNT_DELETE_WAIT_SECONDS=1.0)
    alice = make_user(app, "running@example.com", "Running")
    job_id = "d" * 32
    with app.app_context():
        create_job(job_id, "running.pdf", "pdf", stored_name="source.pdf", user_id=alice["id"])
    _seed_owned_artifacts(app, alice["id"], job_id)

    future = _FakeFuture(cancel_result=False)
    with runner._active_lock:
        runner._active.add(job_id)
        runner._futures[job_id] = future

    finished = threading.Event()

    def finish_job():
        time.sleep(0.2)
        with runner._active_lock:
            runner._active.discard(job_id)
            runner._futures.pop(job_id, None)
        finished.set()

    worker = threading.Thread(target=finish_job)
    worker.start()
    try:
        client = logged_in_client(app, "running@example.com")
        token = csrf_for(client, "/profile")
        started = time.monotonic()
        response = post_form(
            client, "/profile/delete", {"password": DEFAULT_PASSWORD}, token
        )
        elapsed = time.monotonic() - started
        worker.join(timeout=2)
        assert response.status_code == 302
        assert finished.is_set()
        assert elapsed >= 0.15
    finally:
        with runner._active_lock:
            runner._active.discard(job_id)
            runner._futures.pop(job_id, None)
        worker.join(timeout=1)

    with app.app_context():
        assert accounts.get_user_by_id(alice["id"]) is None
        assert get_job(job_id) is None


def test_account_deletion_returns_409_when_job_stays_running(tmp_path):
    from services import runner

    app = make_app(tmp_path, ACCOUNT_DELETE_WAIT_SECONDS=0.0)
    alice = make_user(app, "stuck@example.com", "Stuck")
    job_id = "e" * 32
    with app.app_context():
        create_job(job_id, "stuck.pdf", "pdf", stored_name="source.pdf", user_id=alice["id"])
    _seed_owned_artifacts(app, alice["id"], job_id)

    future = _FakeFuture(cancel_result=False)
    with runner._active_lock:
        runner._active.add(job_id)
        runner._futures[job_id] = future
    try:
        client = logged_in_client(app, "stuck@example.com")
        token = csrf_for(client, "/profile")
        response = post_form(
            client, "/profile/delete", {"password": DEFAULT_PASSWORD}, token
        )
        assert response.status_code == 409
        assert "still processing" in response.get_data(as_text=True)
        assert future.cancel_calls == 1
    finally:
        with runner._active_lock:
            runner._active.discard(job_id)
            runner._futures.pop(job_id, None)

    with app.app_context():
        assert accounts.get_user_by_id(alice["id"]) is not None
        assert get_job(job_id) is not None
    assert (app.config["PATHS"]["uploads"] / job_id / "source.pdf").is_file()


def test_cancel_or_wait_jobs_handles_pending_and_running_jobs():
    from services import runner

    pending_id = "1" * 32
    running_id = "2" * 32
    pending = _FakeFuture(cancel_result=True)
    running = _FakeFuture(cancel_result=False)
    with runner._active_lock:
        runner._active.update({pending_id, running_id})
        runner._futures[pending_id] = pending
        runner._futures[running_id] = running
    try:
        outcome = runner.cancel_or_wait_jobs([pending_id, running_id], timeout=0.05)
        assert outcome == [running_id]
        assert pending.cancel_calls == 1
        assert running.cancel_calls == 1
        with runner._active_lock:
            assert pending_id not in runner._active
            assert pending_id not in runner._futures
            assert running_id in runner._active

        # Once the running job finishes inside the timeout, deletion can go on.
        def release():
            time.sleep(0.1)
            with runner._active_lock:
                runner._active.discard(running_id)
                runner._futures.pop(running_id, None)

        thread = threading.Thread(target=release)
        thread.start()
        assert runner.cancel_or_wait_jobs([running_id], timeout=1.0) == []
        thread.join(timeout=1)
    finally:
        with runner._active_lock:
            runner._active.difference_update({pending_id, running_id})
            runner._futures.pop(pending_id, None)
            runner._futures.pop(running_id, None)


def test_remember_me_sets_httponly_persistent_cookie(tmp_path):
    app = make_app(tmp_path)
    make_user(app, "remember@example.com", "Remember")
    client = app.test_client()
    response = login(
        client, email="remember@example.com", password=DEFAULT_PASSWORD, remember=True
    )
    assert response.status_code == 302
    cookie_headers = response.headers.getlist("Set-Cookie")
    cookies = "\n".join(cookie_headers)
    assert "remember_token=" in cookies
    assert "session=" in cookies
    assert "HttpOnly" in cookies
    assert "SameSite=Lax" in cookies
    assert any("Expires=" in header for header in cookie_headers)
