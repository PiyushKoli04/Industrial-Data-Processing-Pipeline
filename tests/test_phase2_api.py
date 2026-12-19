from __future__ import annotations

import io
from datetime import date, datetime

from openpyxl import load_workbook

from db import get_job
from services.results import load_result
from tests.helpers import csrf_token
from tests.phase2_fixtures import custom_schema, make_result, seed_result


def test_validate_requires_a_stored_result(client):
    response = client.get("/api/jobs/" + "a" * 32 + "/validate")
    assert response.status_code == 409
    assert "not available" in response.get_json()["error"]


def test_validate_returns_schema_records_and_sources(client, app):
    result = make_result()
    seed_result(app, result)

    response = client.get("/api/jobs/" + result.job_id + "/validate")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["schema"]["version"] == "1.0"
    assert payload["file_name"] == result.file_name
    assert {field["key"] for field in payload["available_fields"]} >= {
        "invoice_no",
        "invoice_date",
        "total",
        "customer_name",
    }
    assert payload["available_tables"][0]["headers"] == [
        "Item",
        "Quantity",
        "Amount",
    ]
    assert payload["summary"]["records"] == 3
    assert payload["summary"]["warnings"] >= 1
    assert any(
        record["sheet"] == "Table 1" for record in payload["records"]
    )


def test_records_update_persists_field_and_table_edits(client, app):
    result = make_result()
    job = seed_result(app, result)
    token = csrf_token(client)

    response = client.put(
        f"/api/jobs/{result.job_id}/records",
        json={
            "fields": [
                {"page": 1, "key": "invoice_no", "value": "0007"},
                {"page": 1, "key": "total", "value": "1,500.25"},
            ],
            "cells": [
                {
                    "page": 1,
                    "table_id": "t1",
                    "row": 0,
                    "column": 1,
                    "text": "5",
                }
            ],
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    payload = response.get_json()
    field_record = next(
        record for record in payload["records"] if record["sheet"] == "Extracted data"
    )
    assert field_record["cells"]["invoice_no"]["value"] == "0007"
    assert field_record["cells"]["total"]["value"] == 1500.25
    table_record = next(
        record for record in payload["records"] if record["sheet"] == "Table 1"
    )
    assert table_record["cells"]["quantity"]["value"] == 5

    stored = load_result(app.config["DATA_DIR"], job)
    assert stored is not None
    invoice = next(
        field
        for field in stored.pages[0].fields
        if field.key == "invoice_no"
    )
    assert invoice.value == "0007"
    assert "manually_edited" in invoice.flags
    assert stored.pages[0].tables[0].rows[0].cells[1].text == "5"


def test_records_update_can_clear_a_value(client, app):
    result = make_result()
    job = seed_result(app, result)
    token = csrf_token(client)

    response = client.put(
        f"/api/jobs/{result.job_id}/records",
        json={"fields": [{"page": 1, "key": "total", "value": ""}]},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    payload = response.get_json()
    record = next(
        record for record in payload["records"] if record["sheet"] == "Extracted data"
    )
    assert record["cells"]["total"]["value"] is None

    stored = load_result(app.config["DATA_DIR"], job)
    assert stored is not None
    total = next(field for field in stored.pages[0].fields if field.key == "total")
    assert total.value is None
    assert "manually_edited" in total.flags


def test_records_update_rejects_unknown_field(client, app):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)
    response = client.put(
        f"/api/jobs/{result.job_id}/records",
        json={"fields": [{"page": 1, "key": "unknown", "value": "x"}]},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400
    assert "was not found" in response.get_json()["error"]


def test_schema_save_updates_preview_and_persists(client, app):
    result = make_result()
    job = seed_result(app, result)
    token = csrf_token(client)

    response = client.post(
        f"/api/jobs/{result.job_id}/schema",
        json={"schema": custom_schema().model_dump(mode="json")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["schema"]["sheets"][0]["name"] == "Invoices"
    assert payload["summary"]["records"] == 1
    assert len(payload["records"]) == 1

    stored = load_result(app.config["DATA_DIR"], job)
    assert stored is not None
    assert stored.proposed_schema is not None
    assert stored.proposed_schema.sheets[0].name == "Invoices"


def test_schema_save_rejects_invalid_schema(client, app):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)
    response = client.post(
        f"/api/jobs/{result.job_id}/schema",
        json={"schema": {"version": "1.0", "sheets": []}},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400
    assert "invalid" in response.get_json()["error"].lower()


def test_export_downloads_a_typed_workbook(client, app):
    result = make_result()
    seed_result(app, result)

    response = client.get(f"/api/jobs/{result.job_id}/export.xlsx")
    assert response.status_code == 200
    assert response.mimetype == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    assert response.headers["Cache-Control"] == "private, no-store"
    assert response.data.startswith(b"PK")

    workbook = load_workbook(io.BytesIO(response.data))
    assert workbook.sheetnames == ["Extracted data", "Table 1", "Review Required"]
    fields = workbook["Extracted data"]
    assert fields["C2"].value == "0042"
    assert isinstance(fields["C2"].value, str)
    date_value = fields["D2"].value
    if isinstance(date_value, datetime):
        date_value = date_value.date()
    assert date_value == date(2026, 4, 12)
    assert fields["E2"].value == 1240.5

    with app.app_context():
        job = get_job(result.job_id)
        assert job is not None
        assert job["status"] == "exported"


def test_export_requires_a_schema(client, app):
    result = make_result(with_schema=False)
    seed_result(app, result)
    response = client.get(f"/api/jobs/{result.job_id}/export.xlsx")
    assert response.status_code == 409
    assert "schema" in response.get_json()["error"].lower()


def test_export_requires_a_result(client):
    response = client.get("/api/jobs/" + "a" * 32 + "/export.xlsx")
    assert response.status_code == 409


def test_saved_template_reproduces_the_schema_on_another_document(client, app):
    first = make_result()
    seed_result(app, first)
    second = make_result(job_id="b" * 32, file_name="second_invoice.pdf")
    seed_result(app, second)
    token = csrf_token(client)

    created = client.post(
        "/api/templates",
        json={
            "name": "Invoice columns",
            "schema": first.proposed_schema.model_dump(mode="json"),
        },
        headers={"X-CSRF-Token": token},
    )
    assert created.status_code == 201
    template = created.get_json()

    applied = client.post(
        f"/api/jobs/{second.job_id}/schema",
        json={"schema": template["schema"]},
        headers={"X-CSRF-Token": token},
    )
    assert applied.status_code == 200
    payload = applied.get_json()
    assert payload["schema"] == template["schema"]
    assert payload["summary"]["records"] == 3

    exported = client.get(f"/api/jobs/{second.job_id}/export.xlsx")
    assert exported.status_code == 200
    workbook = load_workbook(io.BytesIO(exported.data))
    assert workbook.sheetnames[:2] == ["Extracted data", "Table 1"]


def test_templates_crud(client, app):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)
    schema = result.proposed_schema.model_dump(mode="json")

    created = client.post(
        "/api/templates",
        json={"name": "Invoice columns", "schema": schema},
        headers={"X-CSRF-Token": token},
    )
    assert created.status_code == 201
    template = created.get_json()
    assert template["name"] == "Invoice columns"
    assert template["schema"]["sheets"][0]["name"] == "Extracted data"

    listing = client.get("/api/templates")
    assert listing.status_code == 200
    assert listing.get_json()["count"] == 1

    detail = client.get(f"/api/templates/{template['id']}")
    assert detail.status_code == 200
    assert detail.get_json()["name"] == "Invoice columns"

    deleted = client.delete(
        f"/api/templates/{template['id']}",
        headers={"X-CSRF-Token": token},
    )
    assert deleted.status_code == 200
    assert deleted.get_json() == {"deleted": True}
    assert client.get(f"/api/templates/{template['id']}").status_code == 404
    assert client.get("/api/templates").get_json()["count"] == 0


def test_template_validation_and_csrf(client, app):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)

    missing_csrf = client.post(
        "/api/templates",
        json={
            "name": "Template",
            "schema": result.proposed_schema.model_dump(mode="json"),
        },
    )
    assert missing_csrf.status_code == 403

    invalid_schema = client.post(
        "/api/templates",
        json={"name": "Template", "schema": {"version": "1.0", "sheets": []}},
        headers={"X-CSRF-Token": token},
    )
    assert invalid_schema.status_code == 400

    blank_name = client.post(
        "/api/templates",
        json={
            "name": "   ",
            "schema": result.proposed_schema.model_dump(mode="json"),
        },
        headers={"X-CSRF-Token": token},
    )
    assert blank_name.status_code == 400
    assert "name" in blank_name.get_json()["error"].lower()


def test_template_pages_render_saved_templates(client, app):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)
    created = client.post(
        "/api/templates",
        json={
            "name": "Reusable invoice",
            "schema": result.proposed_schema.model_dump(mode="json"),
        },
        headers={"X-CSRF-Token": token},
    )
    assert created.status_code == 201

    page = client.get("/templates")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "Reusable invoice" in html
    assert "Load template" in html or "New template" in html


def test_saved_template_reproduces_columns_on_a_second_document(client, app):
    first = make_result()
    seed_result(app, first)
    token = csrf_token(client)
    schema = custom_schema()

    created = client.post(
        "/api/templates",
        json={
            "name": "Reusable invoice",
            "schema": schema.model_dump(mode="json"),
        },
        headers={"X-CSRF-Token": token},
    )
    assert created.status_code == 201
    template = created.get_json()

    second = make_result(job_id="b" * 32, file_name="second_invoice.pdf")
    seed_result(app, second)
    detail = client.get(f"/api/templates/{template['id']}").get_json()
    approved = client.post(
        f"/api/jobs/{second.job_id}/schema",
        json={"schema": detail["schema"]},
        headers={"X-CSRF-Token": token},
    )
    assert approved.status_code == 200

    export = client.get(f"/api/jobs/{second.job_id}/export.xlsx")
    assert export.status_code == 200
    workbook = load_workbook(io.BytesIO(export.data))
    try:
        sheet = workbook["Invoices"]
        assert [cell.value for cell in sheet[1]] == [
            "Source File",
            "Source Page",
            "Invoice Number",
            "Invoice Date",
            "Total",
            "Customer",
            "Note",
            "Blank",
        ]
        assert sheet["A2"].value == "second_invoice.pdf"
        assert sheet["C2"].value == "0042"
        assert sheet["E2"].value == 1240.5
    finally:
        workbook.close()
