from __future__ import annotations

import io
import zipfile

import pytest
from openpyxl import load_workbook

from db import create_job, get_db, get_job
from services.storage import safe_job_dir
from services.templates_store import get_saved_template, save_schema_template
from services.verified_records import (
    create_verified_record,
    list_verified_records,
)
from tests.account_helpers import (
    csrf_for,
    csrf_from,
    csrf_header,
    get_users,
    logged_in_client,
    make_app,
    make_user,
    post_form,
)
from tests.phase2_fixtures import custom_schema, make_result, seed_result

ALICE_JOB = "a" * 32
BOB_JOB = "b" * 32


def _seed_job(app, user_id: str, job_id: str, file_name: str, status: str = "review"):
    with app.app_context():
        create_job(
            job_id,
            file_name,
            "pdf",
            stored_name="source.pdf",
            user_id=user_id,
        )
    doc = make_result(job_id=job_id, file_name=file_name)
    seed_result(app, doc, status=status)
    paths = app.config["PATHS"]
    upload_dir = safe_job_dir(paths["uploads"], job_id)
    upload_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "source.pdf").write_bytes(b"%PDF-1.4\n")
    pages_dir = safe_job_dir(paths["pages"], job_id)
    pages_dir.mkdir(parents=True, exist_ok=True)
    (pages_dir / "page-001.png").write_bytes(b"\x89PNG\r\n\x1a\n")


@pytest.fixture()
def env(tmp_path):
    app = make_app(tmp_path)
    alice = make_user(app, "alice@example.com", "Alice", is_admin=True)
    bob = make_user(app, "bob@example.com", "Bob", is_admin=False)
    _seed_job(app, alice["id"], ALICE_JOB, "alice_secret.pdf")
    _seed_job(app, bob["id"], BOB_JOB, "bob_public.pdf")

    with app.app_context():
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

    alice_client = logged_in_client(app, "alice@example.com")
    bob_client = logged_in_client(app, "bob@example.com")
    return {
        "app": app,
        "alice": alice,
        "bob": bob,
        "alice_client": alice_client,
        "bob_client": bob_client,
        "alice_template": alice_template,
        "bob_template": bob_template,
        "alice_record": alice_record,
        "bob_record": bob_record,
    }


def test_disabled_firebase_local_mode_hides_profile_and_redirects_home(tmp_path):
    app = make_app(tmp_path, FIREBASE_AUTH_ENABLED=False)
    client = app.test_client()

    home = client.get("/")
    assert home.status_code == 200
    html = home.get_data(as_text=True)
    assert 'href="/profile"' not in html
    assert "Change in Settings" in html

    history = client.get("/history")
    assert history.status_code == 200
    history_html = history.get_data(as_text=True)
    assert 'href="/profile"' not in history_html
    assert "Change retention" not in history_html

    profile = client.get("/profile")
    assert profile.status_code == 302
    assert profile.headers["Location"].endswith("/")

    # Local anonymous mode still treats the single workspace owner as admin.
    settings = client.get("/api/settings")
    assert settings.status_code == 200
    assert settings.get_json() == {"auto_approve": "0"}


def test_anonymous_requests_require_login_for_pages_and_apis(env):
    app = env["app"]
    client = app.test_client()
    page_paths = [
        "/",
        f"/jobs/{ALICE_JOB}",
        f"/jobs/{ALICE_JOB}/review",
        "/templates",
        "/stats",
        "/settings",
        "/history",
        "/profile",
    ]
    for path in page_paths:
        response = client.get(path)
        assert response.status_code == 302, path
        assert "/login" in response.headers["Location"], path

    api_paths = [
        "/api/jobs",
        f"/api/jobs/{ALICE_JOB}",
        f"/api/jobs/{ALICE_JOB}/result",
        f"/api/jobs/{ALICE_JOB}/pages/1",
        f"/api/jobs/{ALICE_JOB}/analysis",
        f"/api/jobs/{ALICE_JOB}/validate",
        f"/api/jobs/{ALICE_JOB}/imputation",
        f"/api/jobs/{ALICE_JOB}/export.xlsx",
        f"/api/jobs/{ALICE_JOB}/templates/match",
        "/api/templates",
        f"/api/templates/{env['alice_template']['id']}",
        "/api/verified-records",
        "/api/settings",
        "/api/health",
    ]
    for path in api_paths:
        response = client.get(path)
        assert response.status_code == 401, path
        assert response.get_json()["error"] == "Authentication required.", path

    public = client.get("/healthz")
    assert public.status_code == 200
    assert public.get_json() == {"status": "ok"}


def test_pages_only_show_owned_data(env):
    app = env["app"]
    alice_client = env["alice_client"]
    bob_client = env["bob_client"]

    assert alice_client.get(f"/jobs/{ALICE_JOB}").status_code == 200
    assert bob_client.get(f"/jobs/{ALICE_JOB}").status_code == 404
    assert bob_client.get(f"/jobs/{ALICE_JOB}/review").status_code == 404
    assert alice_client.get(f"/jobs/{ALICE_JOB}/review").status_code == 200
    assert alice_client.get(f"/jobs/{BOB_JOB}").status_code == 404

    alice_home = alice_client.get("/").get_data(as_text=True)
    bob_home = bob_client.get("/").get_data(as_text=True)
    assert "alice_secret.pdf" in alice_home
    assert "bob_public.pdf" not in alice_home
    assert "bob_public.pdf" in bob_home
    assert "alice_secret.pdf" not in bob_home

    bob_history = bob_client.get("/history").get_data(as_text=True)
    assert "bob_public.pdf" in bob_history
    assert "alice_secret.pdf" not in bob_history

    bob_templates = bob_client.get("/templates").get_data(as_text=True)
    assert "Bob Template" in bob_templates
    assert "Alice Template" not in bob_templates

    bob_profile = bob_client.get("/profile").get_data(as_text=True)
    assert "Bob Template" in bob_profile
    assert "Alice Template" not in bob_profile

    bob_stats = bob_client.get("/stats").get_data(as_text=True)
    assert "alice_secret.pdf" not in bob_stats


def test_job_listing_and_status_are_scoped_to_owner(env):
    app = env["app"]
    alice_client = env["alice_client"]
    bob_client = env["bob_client"]

    alice_jobs = alice_client.get("/api/jobs").get_json()
    bob_jobs = bob_client.get("/api/jobs").get_json()
    assert [job["id"] for job in alice_jobs["jobs"]] == [ALICE_JOB]
    assert [job["id"] for job in bob_jobs["jobs"]] == [BOB_JOB]
    assert alice_jobs["total"] == 1
    assert bob_jobs["total"] == 1

    assert alice_client.get(f"/api/jobs/{ALICE_JOB}").status_code == 200
    assert bob_client.get(f"/api/jobs/{ALICE_JOB}").status_code == 404
    assert bob_client.get(f"/api/jobs/{BOB_JOB}").status_code == 200

    alice_result = alice_client.get(f"/api/jobs/{ALICE_JOB}/result")
    assert alice_result.status_code == 200
    assert alice_result.get_json()["file_name"] == "alice_secret.pdf"
    assert bob_client.get(f"/api/jobs/{ALICE_JOB}/result").status_code == 404

    assert alice_client.get(f"/api/jobs/{ALICE_JOB}/validate").status_code == 200
    assert bob_client.get(f"/api/jobs/{ALICE_JOB}/validate").status_code == 404

    assert alice_client.get(f"/api/jobs/{ALICE_JOB}/imputation").status_code == 200
    assert bob_client.get(f"/api/jobs/{ALICE_JOB}/imputation").status_code == 404

    assert alice_client.get(f"/api/jobs/{ALICE_JOB}/pages/1").status_code == 200
    assert bob_client.get(f"/api/jobs/{ALICE_JOB}/pages/1").status_code == 404

    alice_analysis = alice_client.get(f"/api/jobs/{ALICE_JOB}/analysis")
    bob_analysis = bob_client.get(f"/api/jobs/{ALICE_JOB}/analysis")
    assert alice_analysis.status_code == 404
    assert "No analysis" in alice_analysis.get_json()["error"]
    assert bob_analysis.status_code == 404
    assert bob_analysis.get_json()["error"] == "Job not found."

    disabled = bob_client.post(
        f"/api/jobs/{ALICE_JOB}/analysis",
        headers=csrf_header(csrf_for(bob_client, "/")),
    )
    assert disabled.status_code == 404
    assert disabled.get_json()["error"] == "Job not found."


def test_cross_user_mutations_return_404(env):
    app = env["app"]
    bob_client = env["bob_client"]
    token = csrf_for(bob_client, "/")
    headers = csrf_header(token)

    requests = [
        ("post", f"/api/jobs/{ALICE_JOB}/retry", {}),
        ("post", f"/api/jobs/{ALICE_JOB}/fallback", {}),
        ("put", f"/api/jobs/{ALICE_JOB}/records", {"fields": [], "cells": []}),
        ("post", f"/api/jobs/{ALICE_JOB}/imputation", {"fills": []}),
        ("post", f"/api/jobs/{ALICE_JOB}/schema", {"schema": custom_schema().model_dump(mode="json")}),
        ("delete", f"/api/jobs/{ALICE_JOB}", None),
        ("patch", f"/api/jobs/{ALICE_JOB}/label", {"label": "Hijacked"}),
        ("get", f"/api/jobs/{ALICE_JOB}/export.xlsx", None),
        ("get", f"/api/jobs/{ALICE_JOB}/templates/match", None),
    ]
    for method, path, payload in requests:
        response = getattr(bob_client, method)(
            path,
            json=payload,
            headers=headers,
        )
        assert response.status_code == 404, (method, path, response.status_code)
        assert response.get_json()["error"] == "Job not found.", (method, path)

    with app.app_context():
        job = get_job(ALICE_JOB)
        assert job is not None
        assert job["user_id"] == env["alice"]["id"]
        assert job["label"] is None
        assert job["status"] == "review"

    created = bob_client.post(
        "/api/verified-records",
        json={
            "document_type": "invoice",
            "field_key": "total",
            "value": "999.00",
            "source_job_id": ALICE_JOB,
        },
        headers=headers,
    )
    assert created.status_code == 404
    assert created.get_json()["error"] == "Job not found."


def test_templates_are_scoped_and_other_users_get_404(env):
    app = env["app"]
    alice_client = env["alice_client"]
    bob_client = env["bob_client"]
    alice_template = env["alice_template"]
    headers = csrf_header(csrf_for(bob_client, "/"))

    listed = bob_client.get("/api/templates").get_json()
    assert [item["id"] for item in listed["templates"]] == [env["bob_template"]["id"]]

    assert bob_client.get(f"/api/templates/{alice_template['id']}").status_code == 404
    assert alice_client.get(f"/api/templates/{alice_template['id']}").status_code == 200

    blocked_delete = bob_client.delete(
        f"/api/templates/{alice_template['id']}", headers=headers
    )
    assert blocked_delete.status_code == 404
    with app.app_context():
        assert get_saved_template(alice_template["id"], user_id=env["alice"]["id"])

    created = bob_client.post(
        "/api/templates",
        json={"name": "Bob Extra", "schema": custom_schema().model_dump(mode="json")},
        headers=headers,
    )
    assert created.status_code == 201
    with app.app_context():
        assert get_saved_template(created.get_json()["id"], user_id=env["bob"]["id"])
        assert get_saved_template(created.get_json()["id"], user_id=env["alice"]["id"]) is None

    # A non-admin cannot make another user's template their default.
    csrf = csrf_for(bob_client, "/profile")
    update = post_form(
        bob_client,
        "/profile/update",
        {
            "name": "Bob",
            "default_template_id": alice_template["id"],
            "low_confidence_threshold": "0.75",
            "retention_days": "",
        },
        csrf,
    )
    assert update.status_code == 400
    assert "Choose one of your saved templates" in update.get_data(as_text=True)


def test_verified_records_are_scoped_per_user(env):
    app = env["app"]
    alice_client = env["alice_client"]
    bob_client = env["bob_client"]
    alice_record = env["alice_record"]
    bob_record = env["bob_record"]

    alice_listed = alice_client.get("/api/verified-records").get_json()["records"]
    bob_listed = bob_client.get("/api/verified-records").get_json()["records"]
    assert [item["id"] for item in alice_listed] == [alice_record.id]
    assert [item["id"] for item in bob_listed] == [bob_record.id]
    assert "user_id" not in bob_listed[0]

    blocked_delete = bob_client.delete(
        f"/api/verified-records/{alice_record.id}",
        headers=csrf_header(csrf_for(bob_client, "/")),
    )
    assert blocked_delete.status_code == 404
    with app.app_context():
        assert [
            record.id
            for record in list_verified_records(
                app.config["DATA_DIR"], user_id=env["alice"]["id"]
            )
        ] == [alice_record.id]

    # The same value may be verified by both accounts; duplicates within one
    # account are still rejected.
    shared = bob_client.post(
        "/api/verified-records",
        json={
            "document_type": "invoice",
            "field_key": "total",
            "value": alice_record.value,
        },
        headers=csrf_header(csrf_for(bob_client, "/")),
    )
    assert shared.status_code == 201

    duplicate = bob_client.post(
        "/api/verified-records",
        json={
            "document_type": "invoice",
            "field_key": "total",
            "value": alice_record.value,
        },
        headers=csrf_header(csrf_for(bob_client, "/")),
    )
    assert duplicate.status_code == 409


def test_global_settings_are_admin_only_and_whitelisted(env):
    app = env["app"]
    alice_client = env["alice_client"]
    bob_client = env["bob_client"]
    bob_token = csrf_header(csrf_for(bob_client, "/"))

    assert bob_client.get("/api/settings").status_code == 403
    assert bob_client.get("/api/settings").get_json()["error"] == (
        "Admin access is required for global settings."
    )
    denied_put = bob_client.put(
        "/api/settings",
        json={"key": "auto_approve", "value": True},
        headers=bob_token,
    )
    assert denied_put.status_code == 403
    denied_mode = bob_client.post(
        "/api/settings/mode", json={"mode": "offline"}, headers=bob_token
    )
    assert denied_mode.status_code == 403

    bob_settings_page = bob_client.get("/settings").get_data(as_text=True)
    assert "data-mode-choice" not in bob_settings_page
    assert "save-auto-approve" not in bob_settings_page
    assert "managed by an administrator" in bob_settings_page.lower()
    assert "Change in Settings" not in bob_client.get("/").get_data(as_text=True)

    assert alice_client.get("/api/settings").get_json() == {"auto_approve": "0"}
    alice_headers = csrf_header(csrf_for(alice_client, "/"))
    unknown = alice_client.put(
        "/api/settings",
        json={"key": "processing_mode", "value": True},
        headers=alice_headers,
    )
    assert unknown.status_code == 400
    assert unknown.get_json()["error"] == "Unknown setting key."
    bad_value = alice_client.put(
        "/api/settings",
        json={"key": "auto_approve", "value": "yes"},
        headers=alice_headers,
    )
    assert bad_value.status_code == 400
    saved = alice_client.put(
        "/api/settings",
        json={"key": "auto_approve", "value": True},
        headers=alice_headers,
    )
    assert saved.status_code == 200
    assert alice_client.get("/api/settings").get_json() == {"auto_approve": "1"}

    mode_online = alice_client.post(
        "/api/settings/mode", json={"mode": "online"}, headers=alice_headers
    )
    assert mode_online.status_code == 400
    mode_offline = alice_client.post(
        "/api/settings/mode", json={"mode": "offline"}, headers=alice_headers
    )
    assert mode_offline.status_code == 200
    assert mode_offline.get_json()["mode"] == "offline"

    with app.app_context():
        setting = get_db().execute(
            "SELECT value FROM app_settings WHERE key = 'auto_approve'"
        ).fetchone()
        assert setting["value"] == "1"


def test_export_and_files_are_only_served_to_owner(env):
    app = env["app"]
    alice_client = env["alice_client"]
    bob_client = env["bob_client"]

    exported = alice_client.get(f"/api/jobs/{ALICE_JOB}/export.xlsx")
    assert exported.status_code == 200
    assert exported.mimetype == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert "private" in exported.headers["Cache-Control"]
    exported_path = app.config["PATHS"]["exports"] / f"{ALICE_JOB}.xlsx"
    assert exported_path.is_file()

    assert bob_client.get(f"/api/jobs/{ALICE_JOB}/export.xlsx").status_code == 404
    assert bob_client.get(f"/api/jobs/{ALICE_JOB}/pages/1").status_code == 404

    # The stored upload is not reachable through any unauthenticated path.
    assert bob_client.get(f"/data/uploads/{ALICE_JOB}/source.pdf").status_code == 404
    assert bob_client.get(f"/uploads/{ALICE_JOB}/source.pdf").status_code == 404


def test_batch_export_and_merge_only_include_owned_jobs(env):
    app = env["app"]
    alice_client = env["alice_client"]
    bob_client = env["bob_client"]
    headers = csrf_header(csrf_for(bob_client, "/"))

    zip_response = bob_client.post(
        "/api/jobs/export-batch",
        json={"job_ids": [ALICE_JOB, BOB_JOB]},
        headers=headers,
    )
    assert zip_response.status_code == 200
    with zipfile.ZipFile(io.BytesIO(zip_response.data)) as archive:
        names = archive.namelist()
    assert names == [f"{BOB_JOB[:8]}_bob_public.pdf.xlsx"]
    assert all(f"batch_{ALICE_JOB}" not in name for name in names)

    merged = bob_client.post(
        "/api/jobs/merge-export",
        json={"job_ids": [ALICE_JOB, BOB_JOB]},
        headers=headers,
    )
    assert merged.status_code == 200
    workbook = load_workbook(io.BytesIO(merged.data))
    try:
        source_files = {
            sheet.cell(row=2, column=1).value
            for sheet in workbook.worksheets
            if sheet.max_row >= 2
        }
    finally:
        workbook.close()
    assert source_files == {"bob_public.pdf"}

    only_alice = bob_client.post(
        "/api/jobs/export-batch",
        json={"job_ids": [ALICE_JOB]},
        headers=headers,
    )
    assert only_alice.status_code == 400
    assert only_alice.get_json()["error"] == "No valid jobs to export."

    assert bob_client.get(f"/api/jobs/{ALICE_JOB}").status_code == 404
    assert alice_client.get(f"/api/jobs/{ALICE_JOB}").status_code == 200


def test_batch_delete_only_touches_owned_jobs(env):
    app = env["app"]
    bob_client = env["bob_client"]
    bob_extra = "c" * 32
    _seed_job(app, env["bob"]["id"], bob_extra, "bob_extra.pdf")
    headers = csrf_header(csrf_for(bob_client, "/"))

    response = bob_client.post(
        "/api/jobs/delete-batch",
        json={"job_ids": [ALICE_JOB, bob_extra]},
        headers=headers,
    )
    assert response.status_code == 200
    assert response.get_json() == {"deleted": 1, "count": 2}
    with app.app_context():
        assert get_job(ALICE_JOB) is not None
        assert get_job(bob_extra) is None
    assert alice_client_job_still_served(bob_client) is False


def alice_client_job_still_served(client) -> bool:
    # Bob must still not be able to see Alice's surviving job.
    return client.get(f"/api/jobs/{ALICE_JOB}").status_code == 200


def test_upload_assigns_ownership_to_signed_in_user(tmp_path, monkeypatch):
    from routes import api as api_routes
    from tests.helpers import image_bytes

    app = make_app(tmp_path)
    alice = make_user(app, "uploader@example.com", "Uploader", is_admin=True)
    bob = make_user(app, "other@example.com", "Other")
    monkeypatch.setattr(api_routes, "enqueue_job", lambda _app, _job_id: None)
    client = logged_in_client(app, "uploader@example.com")
    headers = csrf_header(csrf_for(client, "/"))

    response = client.post(
        "/api/documents",
        data={"files": (io.BytesIO(image_bytes()), "upload.png")},
        headers=headers,
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.get_data(as_text=True)
    job_id = response.get_json()["jobs"][0]["id"]

    with app.app_context():
        row = get_job(job_id)
        assert row is not None
        assert row["user_id"] == alice["id"]
        assert row["user_id"] != bob["id"]

    assert client.get(f"/api/jobs/{job_id}").status_code == 200
    other = logged_in_client(app, "other@example.com")
    assert other.get(f"/api/jobs/{job_id}").status_code == 404
    assert other.delete(
        f"/api/jobs/{job_id}", headers=csrf_header(csrf_for(other, "/"))
    ).status_code == 404


def test_csrf_is_required_on_api_mutations(env):
    app = env["app"]
    alice_client = env["alice_client"]
    token = csrf_header(csrf_for(alice_client, "/"))

    blocked_requests = [
        ("put", "/api/settings", {"key": "auto_approve", "value": True}),
        ("post", f"/api/jobs/{ALICE_JOB}/label", {"label": "New"}),
        ("patch", f"/api/jobs/{ALICE_JOB}/label", {"label": "New"}),
        ("delete", f"/api/jobs/{ALICE_JOB}", None),
        ("post", "/api/jobs/delete-batch", {"job_ids": [ALICE_JOB]}),
        ("post", "/api/jobs/export-batch", {"job_ids": [ALICE_JOB]}),
        ("post", "/api/jobs/merge-export", {"job_ids": [ALICE_JOB]}),
        ("post", "/api/templates", {"name": "No CSRF"}),
        (
            "delete",
            f"/api/templates/{env['alice_template']['id']}",
            None,
        ),
        (
            "post",
            "/api/verified-records",
            {"document_type": "invoice", "field_key": "total", "value": "1"},
        ),
        ("delete", f"/api/verified-records/{env['alice_record'].id}", None),
        ("put", f"/api/jobs/{ALICE_JOB}/records", {"fields": [], "cells": []}),
        ("post", f"/api/jobs/{ALICE_JOB}/schema", {"schema": {}}),
        ("post", "/api/settings/mode", {"mode": "offline"}),
    ]
    for method, path, payload in blocked_requests:
        response = getattr(alice_client, method)(path, json=payload)
        assert response.status_code == 403, (method, path, response.status_code)
        assert response.get_json()["error"] == "Invalid or missing CSRF token."

    # Bad token is also rejected.
    bad = alice_client.patch(
        f"/api/jobs/{ALICE_JOB}/label",
        json={"label": "New"},
        headers={"X-CSRF-Token": "not-the-token"},
    )
    assert bad.status_code == 403

    with app.app_context():
        job = get_job(ALICE_JOB)
        assert job["label"] is None
        assert job["status"] == "review"
        assert get_saved_template(
            env["alice_template"]["id"], user_id=env["alice"]["id"]
        )

    # With the real token the same mutations are accepted.
    renamed = alice_client.patch(
        f"/api/jobs/{ALICE_JOB}/label",
        json={"label": "Renamed invoice"},
        headers=token,
    )
    assert renamed.status_code == 200
    assert renamed.get_json()["label"] == "Renamed invoice"

    deleted = alice_client.delete(
        f"/api/templates/{env['alice_template']['id']}", headers=token
    )
    assert deleted.status_code == 200
    with app.app_context():
        assert get_saved_template(
            env["alice_template"]["id"], user_id=env["alice"]["id"]
        ) is None
