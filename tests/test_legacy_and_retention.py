from __future__ import annotations

import io
import re
import sqlite3
from datetime import date, datetime, timedelta

import pytest
from werkzeug.datastructures import FileStorage

from db import (
    claim_legacy_data,
    connect_db,
    count_legacy_data,
    create_job,
    get_db,
    get_job,
    init_db,
)
from services import accounts, runner
from services.cleanup import sweep_expired
from services.profile import save_avatar
from services.retention import (
    effective_retention_hours,
    expires_at,
    retention_hours_for_user,
)
from services.templates_store import get_saved_template, save_schema_template
from services.verified_records import (
    create_verified_record,
    list_verified_records,
)
from tests.account_helpers import (
    csrf_for,
    csrf_header,
    get_users,
    logged_in_client,
    make_app,
    make_user,
    signup,
)
from tests.phase2_fixtures import custom_schema

LEGACY_JOB = "f" * 32


def _seed_legacy_rows(app):
    with app.app_context():
        create_job(
            LEGACY_JOB,
            "legacy_invoice.pdf",
            "pdf",
            stored_name="source.pdf",
        )
        template = save_schema_template("Legacy Template", custom_schema())
        record = create_verified_record(
            app.config["DATA_DIR"],
            document_type="invoice",
            field_key="total",
            value="444.00",
        )
    return template, record


def _artifact_paths(app, job_id):
    paths = app.config["PATHS"]
    upload_dir = paths["uploads"] / job_id
    pages_dir = paths["pages"] / job_id
    upload_dir.mkdir(parents=True, exist_ok=True)
    pages_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "source.pdf").write_bytes(b"%PDF-1.4\n")
    (pages_dir / "page-001.png").write_bytes(b"\x89PNG\r\n\x1a\n")
    result = paths["results"] / f"{job_id}.json"
    export = paths["exports"] / f"{job_id}.xlsx"
    batch = paths["exports"] / f"batch_{job_id}.xlsx"
    result.write_text("{}", encoding="utf-8")
    export.write_bytes(b"xlsx")
    batch.write_bytes(b"batch")
    return [upload_dir, pages_dir, result, export, batch]


def test_unowned_legacy_rows_are_invisible_to_regular_users(tmp_path):
    app = make_app(tmp_path)
    alice = make_user(app, "alice@example.com", "Alice", is_admin=True)
    legacy_template, legacy_record = _seed_legacy_rows(app)

    client = logged_in_client(app, "alice@example.com")
    assert client.get("/").status_code == 200
    assert "legacy_invoice.pdf" not in client.get("/").get_data(as_text=True)

    jobs = client.get("/api/jobs").get_json()
    assert jobs["jobs"] == []
    assert jobs["total"] == 0
    assert client.get(f"/api/jobs/{LEGACY_JOB}").status_code == 404
    assert client.get(f"/jobs/{LEGACY_JOB}").status_code == 404
    assert client.get(f"/jobs/{LEGACY_JOB}/review").status_code == 404
    assert client.get(f"/api/jobs/{LEGACY_JOB}/export.xlsx").status_code == 404

    assert "legacy_invoice.pdf" not in client.get("/history").get_data(as_text=True)
    assert client.get("/api/templates").get_json()["templates"] == []
    assert "Legacy Template" not in client.get("/templates").get_data(as_text=True)
    assert client.get(
        f"/api/templates/{legacy_template['id']}"
    ).status_code == 404
    assert client.get("/api/verified-records").get_json()["records"] == []

    with app.app_context():
        assert count_legacy_data() == {"jobs": 1, "templates": 1}
        job = get_job(LEGACY_JOB)
        assert job is not None and job["user_id"] is None
        assert get_saved_template(legacy_template["id"]) is not None
        assert get_saved_template(
            legacy_template["id"], user_id=alice["id"]
        ) is None
        assert [record.id for record in list_verified_records(
            app.config["DATA_DIR"], user_id=alice["id"]
        )] == []
        assert [record.id for record in list_verified_records(
            app.config["DATA_DIR"]
        )] == [legacy_record.id]


def test_signup_only_claims_legacy_data_when_enabled(tmp_path):
    app = make_app(tmp_path, CLAIM_LEGACY_DATA=True)
    legacy_template, legacy_record = _seed_legacy_rows(app)

    client = app.test_client()
    form = " ".join(client.get("/signup").get_data(as_text=True).split())
    assert "Existing documents on this device (1 job, 1 template)" in form
    assert "will be linked to this new account" in form

    response = signup(client, email="owner@example.com", name="Owner")
    assert response.status_code == 302
    owner = get_users(app)[0]

    with app.app_context():
        assert get_job(LEGACY_JOB)["user_id"] == owner["id"]
        assert get_saved_template(legacy_template["id"], user_id=owner["id"])
        assert [record.id for record in list_verified_records(
            app.config["DATA_DIR"], user_id=owner["id"]
        )] == [legacy_record.id]
        assert count_legacy_data() == {"jobs": 0, "templates": 0}

    home = client.get("/").get_data(as_text=True)
    assert "legacy_invoice.pdf" in home
    assert [job["id"] for job in client.get("/api/jobs").get_json()["jobs"]] == [
        LEGACY_JOB
    ]


def test_signup_does_not_claim_legacy_data_when_disabled(tmp_path):
    app = make_app(tmp_path, CLAIM_LEGACY_DATA=False)
    legacy_template, legacy_record = _seed_legacy_rows(app)

    client = app.test_client()
    form = client.get("/signup").get_data(as_text=True)
    assert "Existing documents on this device" not in form
    response = signup(client, email="owner@example.com", name="Owner")
    assert response.status_code == 302
    owner = get_users(app)[0]

    with app.app_context():
        assert get_job(LEGACY_JOB)["user_id"] is None
        assert get_saved_template(
            legacy_template["id"], user_id=owner["id"]
        ) is None
        assert count_legacy_data() == {"jobs": 1, "templates": 1}
        assert list_verified_records(
            app.config["DATA_DIR"], user_id=owner["id"]
        ) == []
    home = client.get("/").get_data(as_text=True)
    assert "legacy_invoice.pdf" not in home


def test_claim_legacy_cli_command(tmp_path):
    app = make_app(tmp_path)
    legacy_template, legacy_record = _seed_legacy_rows(app)
    owner = make_user(app, "cli@example.com", "Cli")
    other = make_user(app, "other@example.com", "Other")
    runner_cli = app.test_cli_runner()

    result = runner_cli.invoke(
        args=["claim-legacy-data", "--email", "cli@example.com"]
    )
    assert result.exit_code == 0, result.output
    assert "Claimed 1 job(s), 1 template(s) and 1 verified record(s)." in result.output

    with app.app_context():
        assert get_job(LEGACY_JOB)["user_id"] == owner["id"]
        assert get_saved_template(legacy_template["id"], user_id=owner["id"])
        assert [record.id for record in list_verified_records(
            app.config["DATA_DIR"], user_id=owner["id"]
        )] == [legacy_record.id]
        assert count_legacy_data() == {"jobs": 0, "templates": 0}
        # Nothing was assigned to another account.
        assert [record.id for record in list_verified_records(
            app.config["DATA_DIR"], user_id=other["id"]
        )] == []

    unknown = runner_cli.invoke(
        args=["claim-legacy-data", "--email", "missing@example.com"]
    )
    assert unknown.exit_code != 0
    assert "No account exists with that email." in unknown.output


def test_testing_legacy_bootstrap_creates_admin_and_claims_rows(tmp_path):
    app = make_app(
        tmp_path,
        TESTING=True,
        TESTING_LEGACY_AUTH=True,
        DISPLAY_NAME="Navin",
    )
    legacy_template, legacy_record = _seed_legacy_rows(app)
    assert get_users(app) == []

    client = app.test_client()
    home = client.get("/")
    assert home.status_code == 200
    html = home.get_data(as_text=True)
    assert "Hello, Navin" in html
    assert "legacy_invoice.pdf" in html

    users = get_users(app)
    assert len(users) == 1
    legacy_user = users[0]
    assert legacy_user["email"] == "legacy@localhost"
    assert legacy_user["name"] == "Navin"
    assert legacy_user["is_admin"] == 1
    assert legacy_user["email_verified_at"] is not None

    with app.app_context():
        assert get_job(LEGACY_JOB)["user_id"] == legacy_user["id"]
        assert get_saved_template(
            legacy_template["id"], user_id=legacy_user["id"]
        )
        assert [record.id for record in list_verified_records(
            app.config["DATA_DIR"], user_id=legacy_user["id"]
        )] == [legacy_record.id]
        assert count_legacy_data() == {"jobs": 0, "templates": 0}

    assert client.get("/profile").status_code == 200
    assert client.get("/settings").status_code == 200
    assert len(get_users(app)) == 1


def test_testing_legacy_user_is_never_activated_outside_testing(tmp_path):
    app = make_app(
        tmp_path,
        TESTING=False,
        TESTING_LEGACY_AUTH=True,
        DISPLAY_NAME="Navin",
    )
    _seed_legacy_rows(app)
    client = app.test_client()

    root = client.get("/")
    assert root.status_code == 302
    assert "/signup" in root.headers["Location"]
    api = client.get("/api/jobs")
    assert api.status_code == 401
    assert api.get_json()["error"] == "Authentication required."
    assert client.get("/signup").status_code == 200

    users = get_users(app)
    assert users == []
    with app.app_context():
        assert get_job(LEGACY_JOB)["user_id"] is None
        assert count_legacy_data() == {"jobs": 1, "templates": 1}


def test_testing_legacy_bootstrap_stops_once_any_user_exists(tmp_path):
    app = make_app(tmp_path, TESTING=True, TESTING_LEGACY_AUTH=True)
    real = make_user(app, "real@example.com", "Real")
    _seed_legacy_rows(app)

    client = app.test_client()
    root = client.get("/")
    assert root.status_code == 302
    assert "/login" in root.headers["Location"]
    assert client.get("/api/jobs").status_code == 401

    users = get_users(app)
    assert [user["id"] for user in users] == [real["id"]]
    with app.app_context():
        assert get_job(LEGACY_JOB)["user_id"] is None
        assert count_legacy_data() == {"jobs": 1, "templates": 1}

    signed_in = logged_in_client(app, "real@example.com")
    assert signed_in.get("/api/jobs").get_json()["jobs"] == []
    assert signed_in.get(f"/api/jobs/{LEGACY_JOB}").status_code == 404


def test_testing_legacy_bootstrap_disabled_by_flag(tmp_path):
    app = make_app(tmp_path, TESTING=True, TESTING_LEGACY_AUTH=False)
    client = app.test_client()
    root = client.get("/")
    assert root.status_code == 302
    assert "/signup" in root.headers["Location"]
    assert get_users(app) == []


def test_migration_rebuilds_old_verified_records_with_per_user_unique(tmp_path):
    data_dir = tmp_path / "data"
    connection = connect_db(data_dir)
    try:
        connection.execute(
            """
            CREATE TABLE verified_records (
                id TEXT PRIMARY KEY,
                document_type TEXT NOT NULL,
                field_key TEXT NOT NULL,
                value TEXT NOT NULL,
                source_job_id TEXT,
                verified_by TEXT,
                verified_at TEXT NOT NULL,
                notes TEXT,
                UNIQUE (document_type, field_key, value)
            )
            """
        )
        connection.execute(
            """
            INSERT INTO verified_records (
                id, document_type, field_key, value, verified_at, notes
            ) VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                "legacy-record",
                "invoice",
                "total",
                "500.00",
                "2026-01-01T10:00:00",
                "old row",
            ),
        )
        connection.commit()
    finally:
        connection.close()

    app = make_app(tmp_path)

    with app.app_context():
        db = get_db()
        table_sql = db.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' "
            "AND name = 'verified_records'"
        ).fetchone()["sql"]
        assert "user_id" in table_sql
        assert "user_id, document_type" in table_sql
        row = db.execute(
            "SELECT * FROM verified_records WHERE id = 'legacy-record'"
        ).fetchone()
        assert row is not None
        assert row["user_id"] is None
        assert row["value"] == "500.00"
        assert row["notes"] == "old row"
        assert (
            db.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table' "
                "AND name = 'verified_records_migration_old'"
            ).fetchone()
            is None
        )

        # Identical values are now allowed for different users...
        for record_id, user_id in (("u1", "a" * 32), ("u2", "b" * 32)):
            db.execute(
                """
                INSERT INTO verified_records (
                    id, user_id, document_type, field_key, value, verified_at
                ) VALUES (?, ?, 'invoice', 'total', '500.00', '2026-02-01T10:00:00')
                """,
                (record_id, user_id),
            )
        # ...but still rejected twice for the same user.
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                """
                INSERT INTO verified_records (
                    id, user_id, document_type, field_key, value, verified_at
                ) VALUES ('u3', ?, 'invoice', 'total', '500.00', '2026-02-01T10:00:00')
                """,
                ("a" * 32,),
            )
        db.rollback()

        # Migration is idempotent and keeps the preserved row.
        init_db()
        assert (
            db.execute(
                "SELECT COUNT(*) FROM verified_records WHERE id = 'legacy-record'"
            ).fetchone()[0]
            == 1
        )


def test_effective_retention_helper_rules():
    assert effective_retention_hours(24, None, 90) == 24
    assert effective_retention_hours(24, 0, 90) == 24
    assert effective_retention_hours(24, 1, 90) == 24
    assert effective_retention_hours(72, 1, 90) == 72
    assert effective_retention_hours(72, 4, 90) == 96
    assert effective_retention_hours(24, 2, 90) == 48
    assert effective_retention_hours(24, 500, 90) == 2160
    assert effective_retention_hours(0, 2, 90) == 48
    assert effective_retention_hours(24, "bad", 90) == 24

    config = {"RETENTION_HOURS": 12, "MAX_USER_RETENTION_DAYS": 30}
    assert retention_hours_for_user(config, None) == 12
    assert retention_hours_for_user(config, {"retention_days": None}) == 12
    assert retention_hours_for_user(config, {"retention_days": 10}) == 240
    assert retention_hours_for_user(config, {"retention_days": 100}) == 720

    assert expires_at("2026-12-01T10:00:00", 24, None, 90) == (
        "2026-12-02T10:00:00"
    )
    assert expires_at("2026-12-01T10:00:00", 24, 3, 90) == (
        "2026-12-04T10:00:00"
    )
    assert expires_at("2026-12-01T10:00:00", 0, None, 90) is None
    assert expires_at(None, 24, None, 90) is None


def _make_job(
    app,
    user_id: str,
    job_id: str,
    file_name: str,
    *,
    created_at: str,
    status: str = "review",
    pages: int = 2,
    confidence: float | None = 0.9,
    label: str | None = None,
    result_path: str | None = None,
):
    with app.app_context():
        create_job(
            job_id,
            file_name,
            "pdf",
            stored_name="source.pdf",
            user_id=user_id,
        )
        db = get_db()
        db.execute(
            """
            UPDATE jobs
            SET created_at = ?, updated_at = ?, status = ?, pages = ?,
                confidence = ?, label = ?, result_path = ?
            WHERE id = ?
            """,
            (
                created_at,
                created_at,
                status,
                pages,
                confidence,
                label,
                result_path,
                job_id,
            ),
        )
        db.commit()


def test_sweep_respects_per_user_and_base_retention(tmp_path):
    now = datetime(2026, 12, 10, 12, 0, 0)
    app = make_app(
        tmp_path,
        RETENTION_HOURS=24,
        MAX_USER_RETENTION_DAYS=90,
        TESTING_LEGACY_AUTH=False,
    )
    default_user = make_user(app, "default@example.com", "Default")
    keeper = make_user(app, "keeper@example.com", "Keeper")
    with app.app_context():
        accounts.update_user(keeper["id"], retention_days=2)

    default_id = "a" * 32
    keeper_recent_id = "b" * 32
    keeper_old_id = "c" * 32
    _make_job(
        app,
        default_user["id"],
        default_id,
        "default.pdf",
        created_at=(now - timedelta(hours=36)).isoformat(timespec="seconds"),
    )
    _make_job(
        app,
        keeper["id"],
        keeper_recent_id,
        "keeper_recent.pdf",
        created_at=(now - timedelta(hours=36)).isoformat(timespec="seconds"),
    )
    _make_job(
        app,
        keeper["id"],
        keeper_old_id,
        "keeper_old.pdf",
        created_at=(now - timedelta(hours=60)).isoformat(timespec="seconds"),
    )
    paths = {
        job_id: _artifact_paths(app, job_id)
        for job_id in (default_id, keeper_recent_id, keeper_old_id)
    }

    counts = sweep_expired(app, now=now)
    assert counts["expired"] == 2
    assert counts["errors"] == 0
    with app.app_context():
        assert get_job(default_id)["status"] == "expired"
        assert get_job(keeper_recent_id)["status"] == "review"
        assert get_job(keeper_old_id)["status"] == "expired"
    assert not any(path.exists() for path in paths[default_id])
    assert not any(path.exists() for path in paths[keeper_old_id])
    assert all(path.exists() for path in paths[keeper_recent_id])


def test_user_retention_cannot_shorten_the_base_window(tmp_path):
    now = datetime(2026, 12, 10, 12, 0, 0)
    app = make_app(
        tmp_path,
        RETENTION_HOURS=72,
        MAX_USER_RETENTION_DAYS=90,
        TESTING_LEGACY_AUTH=False,
    )
    user = make_user(app, "short@example.com", "Short")
    with app.app_context():
        accounts.update_user(user["id"], retention_days=1)
    job_id = "d" * 32
    _make_job(
        app,
        user["id"],
        job_id,
        "kept.pdf",
        created_at=(now - timedelta(hours=48)).isoformat(timespec="seconds"),
    )
    artifacts = _artifact_paths(app, job_id)

    counts = sweep_expired(app, now=now)
    assert counts["expired"] == 0
    with app.app_context():
        assert get_job(job_id)["status"] == "review"
    assert all(path.exists() for path in artifacts)


def test_sweep_caps_user_retention_at_max_days(tmp_path):
    now = datetime(2026, 12, 10, 12, 0, 0)
    app = make_app(
        tmp_path,
        RETENTION_HOURS=24,
        MAX_USER_RETENTION_DAYS=10,
        TESTING_LEGACY_AUTH=False,
    )
    user = make_user(app, "cap@example.com", "Cap")
    # Simulates an old/bad DB value beyond the configured cap.
    with app.app_context():
        accounts.update_user(user["id"], retention_days=50)
    job_id = "e" * 32
    _make_job(
        app,
        user["id"],
        job_id,
        "capped.pdf",
        created_at=(now - timedelta(days=11)).isoformat(timespec="seconds"),
    )
    artifacts = _artifact_paths(app, job_id)

    counts = sweep_expired(app, now=now)
    assert counts["expired"] == 1
    assert not any(path.exists() for path in artifacts)


def _seed_history_jobs(app):
    alice = make_user(app, "alice@example.com", "Alice")
    bob = make_user(app, "bob@example.com", "Bob")
    j1, j2, j3 = "1" * 32, "2" * 32, "3" * 32
    _make_job(
        app,
        alice["id"],
        j1,
        "invoice_one.pdf",
        created_at="2026-12-09T09:00:00",
        status="review",
        pages=2,
        confidence=0.88,
        label="Rent invoice",
        result_path=f"results/{j1}.json",
    )
    _make_job(
        app,
        alice["id"],
        j2,
        "receipt_two.pdf",
        created_at="2026-12-05T09:00:00",
        status="exported",
        pages=1,
        confidence=0.95,
        result_path=f"results/{j2}.json",
    )
    _make_job(
        app,
        alice["id"],
        j3,
        "old_scan.pdf",
        created_at="2026-12-01T09:00:00",
        status="expired",
        pages=1,
        confidence=None,
    )
    _make_job(
        app,
        bob["id"],
        "9" * 32,
        "secret_other.pdf",
        created_at="2026-12-08T09:00:00",
        status="review",
    )
    return alice, bob, j1, j2, j3


def _visible_job_ids(html: str) -> list[str]:
    return re.findall(r'data-history-row="([^"]+)"', html)


def test_history_lists_user_jobs_with_details_and_expiry(tmp_path):
    app = make_app(tmp_path, RETENTION_HOURS=24, MAX_USER_RETENTION_DAYS=90)
    alice, _bob, j1, j2, j3 = _seed_history_jobs(app)
    client = logged_in_client(app, "alice@example.com")

    response = client.get("/history")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert _visible_job_ids(html) == [j1, j2, j3]
    assert "secret_other.pdf" not in html
    assert "Rent invoice" in html
    assert "invoice_one.pdf" in html
    assert "3 results" in html
    assert "Page 1 of 1" in html
    assert f"/jobs/{j1}/review" in html
    assert f'data-reexport-job="{j1}"' in html
    assert "Exported" in html
    assert "Not exported" in html
    assert "Expires 2026-12-10 09:00" in html
    assert "Expires 2026-12-06 09:00" in html
    assert "Files were removed after retention." in html
    assert "88% confidence" in html
    assert "No score" in html
    assert "2 pages" in html

    # Per-user retention extends expiry on both the page and API.
    with app.app_context():
        accounts.update_user(alice["id"], retention_days=3)
    html = client.get("/history").get_data(as_text=True)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html))
    assert "Stored files are removed automatically after 3 days" in text
    assert "Expires 2026-12-12 09:00" in html
    jobs = client.get("/api/jobs").get_json()["jobs"]
    by_id = {job["id"]: job for job in jobs}
    assert by_id[j1]["expires_at"] == "2026-12-12T09:00:00"
    assert by_id[j2]["expires_at"] == "2026-12-08T09:00:00"


def test_history_filters_search_status_dates_exported(tmp_path):
    app = make_app(tmp_path)
    _alice, _bob, j1, j2, j3 = _seed_history_jobs(app)
    client = logged_in_client(app, "alice@example.com")

    def ids(query: str) -> list[str]:
        response = client.get(f"/history?{query}")
        assert response.status_code == 200
        return _visible_job_ids(response.get_data(as_text=True))

    assert ids("q=rent") == [j1]
    assert ids("q=receipt") == [j2]
    assert ids("q=missing") == []
    assert "0 results" in client.get("/history?q=missing").get_data(as_text=True)

    assert ids("status=exported") == [j2]
    assert ids("status=review") == [j1]
    assert ids("status=expired") == [j3]
    assert ids("status=bogus") == [j1, j2, j3]

    assert ids("exported=1") == [j2]
    assert ids("exported=0") == [j1, j3]

    assert ids("date_from=2026-12-05&date_to=2026-12-09") == [j1, j2]
    assert ids("date_from=2026-12-06") == [j1]
    assert ids("date_to=2026-12-05") == [j2, j3]

    invalid = client.get("/history?date_from=not-a-date")
    assert invalid.status_code == 200
    assert "Use YYYY-MM-DD for date filters." in invalid.get_data(as_text=True)
    assert _visible_job_ids(invalid.get_data(as_text=True)) == [j1, j2, j3]


def test_history_pagination(tmp_path):
    app = make_app(tmp_path)
    alice = make_user(app, "alice@example.com", "Alice")
    base = datetime(2026, 12, 1, 10, 0, 0)
    job_ids = []
    for index in range(12):
        job_id = f"{0x100 + index:032x}"
        job_ids.append(job_id)
        _make_job(
            app,
            alice["id"],
            job_id,
            f"doc_{index:02d}.pdf",
            created_at=(base + timedelta(hours=index)).isoformat(
                timespec="seconds"
            ),
        )
    newest_first = list(reversed(job_ids))
    client = logged_in_client(app, "alice@example.com")

    page_one = client.get("/history").get_data(as_text=True)
    assert _visible_job_ids(page_one) == newest_first[:10]
    assert "12 results" in page_one
    assert "Page 1 of 2" in page_one
    assert "doc_01.pdf" not in page_one
    assert "doc_00.pdf" not in page_one
    assert "?page=2" in page_one

    page_two = client.get("/history?page=2").get_data(as_text=True)
    assert _visible_job_ids(page_two) == newest_first[10:]
    assert "Page 2 of 2" in page_two
    assert "doc_01.pdf" in page_two
    assert "doc_00.pdf" in page_two
    assert "doc_11.pdf" not in page_two
    assert "?page=1" in page_two

    clamped = client.get("/history?page=99").get_data(as_text=True)
    assert _visible_job_ids(clamped) == newest_first[10:]
    assert "Page 2 of 2" in clamped


def test_home_greeting_avatar_and_day_pills_are_per_user(tmp_path):
    app = make_app(tmp_path)
    alice = make_user(app, "alice@example.com", "Alice")
    bob = make_user(app, "bob@example.com", "Bob")
    today = date.today()
    today_label = today.strftime("%A, %d %B")
    today_stamp = f"{today.isoformat()}T10:00:00"
    _make_job(app, alice["id"], "a" * 32, "alice_one.pdf", created_at=today_stamp)
    _make_job(app, alice["id"], "b" * 32, "alice_two.pdf", created_at=today_stamp)
    _make_job(app, bob["id"], "c" * 32, "bob_one.pdf", created_at=today_stamp)

    # Give Alice an avatar so the home profile chip renders it.
    buffer = io.BytesIO()
    from PIL import Image

    Image.new("RGB", (20, 20), (10, 20, 30)).save(buffer, format="PNG")
    with app.app_context():
        filename = save_avatar(
            app.config["DATA_DIR"],
            alice["id"],
            FileStorage(stream=io.BytesIO(buffer.getvalue()), filename="a.png"),
        )
        accounts.update_user(alice["id"], avatar_filename=filename)

    alice_html = logged_in_client(app, "alice@example.com").get("/").get_data(
        as_text=True
    )
    bob_html = logged_in_client(app, "bob@example.com").get("/").get_data(
        as_text=True
    )

    assert "Hello, Alice" in alice_html
    assert 'src="/profile/avatar"' in alice_html
    assert "alice_one.pdf" in alice_html
    assert "bob_one.pdf" not in alice_html
    assert f'aria-label="{today_label}, 2 documents"' in alice_html

    assert "Hello, Bob" in bob_html
    assert "bob_one.pdf" in bob_html
    assert "alice_one.pdf" not in bob_html
    assert f'aria-label="{today_label}, 1 document"' in bob_html
    assert "2 documents" not in bob_html


def test_rename_job_validation_and_history_reflects_label(tmp_path):
    app = make_app(tmp_path)
    alice = make_user(app, "alice@example.com", "Alice")
    job_id = "1" * 32
    _make_job(
        app,
        alice["id"],
        job_id,
        "original.pdf",
        created_at="2026-12-09T09:00:00",
    )
    client = logged_in_client(app, "alice@example.com")
    headers = csrf_header(csrf_for(client, "/"))

    renamed = client.patch(
        f"/api/jobs/{job_id}/label",
        json={"label": "  Quarterly   report "},
        headers=headers,
    )
    assert renamed.status_code == 200
    assert renamed.get_json() == {
        "id": job_id,
        "label": "Quarterly report",
        "file_name": "original.pdf",
    }
    with app.app_context():
        assert get_job(job_id)["label"] == "Quarterly report"
    history = client.get("/history").get_data(as_text=True)
    assert "Quarterly report" in history
    assert "original.pdf" in history

    too_long = client.patch(
        f"/api/jobs/{job_id}/label",
        json={"label": "x" * 121},
        headers=headers,
    )
    assert too_long.status_code == 400
    assert "120 characters" in too_long.get_json()["error"]

    max_length = client.patch(
        f"/api/jobs/{job_id}/label",
        json={"label": "x" * 120},
        headers=headers,
    )
    assert max_length.status_code == 200
    assert max_length.get_json()["label"] == "x" * 120

    control = client.patch(
        f"/api/jobs/{job_id}/label",
        json={"label": "Bad\x01Label"},
        headers=headers,
    )
    assert control.status_code == 400
    assert control.get_json()["error"] == "Label contains invalid characters."

    not_text = client.patch(
        f"/api/jobs/{job_id}/label",
        json={"label": 123},
        headers=headers,
    )
    assert not_text.status_code == 400
    assert not_text.get_json()["error"] == "Label must be text."

    cleared = client.patch(
        f"/api/jobs/{job_id}/label",
        json={"label": "   "},
        headers=headers,
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["label"] is None
    with app.app_context():
        assert get_job(job_id)["label"] is None
    assert "original.pdf" in client.get("/history").get_data(as_text=True)


def test_delete_job_removes_files_and_refuses_while_running(tmp_path):
    app = make_app(tmp_path, ACCOUNT_DELETE_WAIT_SECONDS=0.0)
    alice = make_user(app, "alice@example.com", "Alice")
    job_id = "4" * 32
    _make_job(
        app,
        alice["id"],
        job_id,
        "delete_me.pdf",
        created_at="2026-12-09T09:00:00",
    )
    artifacts = _artifact_paths(app, job_id)
    client = logged_in_client(app, "alice@example.com")
    headers = csrf_header(csrf_for(client, "/"))

    with runner._active_lock:
        runner._active.add(job_id)
    try:
        blocked = client.delete(f"/api/jobs/{job_id}", headers=headers)
        assert blocked.status_code == 409
        assert "still processing" in blocked.get_json()["error"]
        with app.app_context():
            assert get_job(job_id) is not None
        assert all(path.exists() for path in artifacts)
    finally:
        with runner._active_lock:
            runner._active.discard(job_id)

    deleted = client.delete(f"/api/jobs/{job_id}", headers=headers)
    assert deleted.status_code == 200
    payload = deleted.get_json()
    assert payload["deleted"] is True
    assert payload["id"] == job_id
    assert payload["files_removed"] >= 5
    with app.app_context():
        assert get_job(job_id) is None
    assert not any(path.exists() for path in artifacts)
    assert f'data-history-row="{job_id}"' not in client.get(
        "/history"
    ).get_data(as_text=True)
