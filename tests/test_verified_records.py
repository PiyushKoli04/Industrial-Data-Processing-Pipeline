from __future__ import annotations

from db import get_db
from tests.helpers import csrf_token


def test_verified_records_table_is_created_by_init_db(app):
    with app.app_context():
        row = get_db().execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = ?",
            ("verified_records",),
        ).fetchone()
    assert row is not None


def test_create_list_filter_and_delete_verified_record(client):
    token = csrf_token(client)
    headers = {"X-CSRF-Token": token}
    created = client.post(
        "/api/verified-records",
        json={
            "document_type": "invoice",
            "field_key": "total",
            "value": "1240.50",
            "verified_by": "tester",
            "notes": "checked against signed copy",
        },
        headers=headers,
    )
    assert created.status_code == 201
    record = created.get_json()
    assert record["document_type"] == "invoice"
    assert record["field_key"] == "total"
    assert record["value"] == "1240.50"
    assert record["verified_by"] == "tester"
    assert len(record["id"]) == 32

    listed = client.get("/api/verified-records")
    assert listed.status_code == 200
    assert [item["id"] for item in listed.get_json()["records"]] == [record["id"]]

    filtered = client.get(
        "/api/verified-records",
        query_string={"document_type": "invoice", "field_key": "total"},
    )
    assert len(filtered.get_json()["records"]) == 1

    other = client.get(
        "/api/verified-records",
        query_string={"document_type": "receipt"},
    )
    assert other.get_json()["records"] == []

    duplicate = client.post(
        "/api/verified-records",
        json={
            "document_type": "invoice",
            "field_key": "total",
            "value": "1240.50",
        },
        headers=headers,
    )
    assert duplicate.status_code == 409

    deleted = client.delete(
        f"/api/verified-records/{record['id']}",
        headers=headers,
    )
    assert deleted.status_code == 200
    assert deleted.get_json() == {"deleted": True}
    assert client.get("/api/verified-records").get_json()["records"] == []
    assert (
        client.delete(
            f"/api/verified-records/{record['id']}",
            headers=headers,
        ).status_code
        == 404
    )


def test_verified_record_validation_errors(client):
    headers = {"X-CSRF-Token": csrf_token(client)}
    missing_value = client.post(
        "/api/verified-records",
        json={"document_type": "invoice", "field_key": "total"},
        headers=headers,
    )
    assert missing_value.status_code == 400

    bad_type = client.post(
        "/api/verified-records",
        json={"document_type": "passport", "field_key": "total", "value": "10"},
        headers=headers,
    )
    assert bad_type.status_code == 400

    bad_field = client.post(
        "/api/verified-records",
        json={"document_type": "invoice", "field_key": "Total Amount", "value": "10"},
        headers=headers,
    )
    assert bad_field.status_code == 400

    not_object = client.post(
        "/api/verified-records",
        json=["not", "an", "object"],
        headers=headers,
    )
    assert not_object.status_code == 400

    bad_filter = client.get(
        "/api/verified-records",
        query_string={"document_type": "passport"},
    )
    assert bad_filter.status_code == 400


def test_numeric_verified_value_is_stored_as_text(client):
    created = client.post(
        "/api/verified-records",
        json={"document_type": "invoice", "field_key": "total", "value": 250.5},
        headers={"X-CSRF-Token": csrf_token(client)},
    )
    assert created.status_code == 201
    assert created.get_json()["value"] == "250.5"
