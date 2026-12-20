from __future__ import annotations

import io
import json
from pathlib import Path

import pytest
from openpyxl import load_workbook

from db import get_job
from schemas import TableCell, TableRow
from services.imputation import (
    ImputationError,
    apply_fills,
    detect_missing_numeric_values,
    load_imputations,
    merge_imputations,
    prune_stale_imputations,
    write_imputations,
)
from services.results import load_result
from tests.helpers import csrf_token
from tests.phase2_fixtures import make_result, seed_result


def numeric_result():
    result = make_result()
    table = result.pages[0].tables[0]
    table.headers = ["Item", "Units", "Amount"]
    table.rows = [
        TableRow(
            cells=[
                TableCell(text="Pen"),
                TableCell(text="10"),
                TableCell(text="100.00"),
            ]
        ),
        TableRow(
            cells=[
                TableCell(text="Pencil"),
                TableCell(text=""),
                TableCell(text="200.00"),
            ]
        ),
        TableRow(
            cells=[
                TableCell(text="Eraser"),
                TableCell(text="30"),
                TableCell(text=""),
            ]
        ),
        TableRow(
            cells=[
                TableCell(text="Ink"),
                TableCell(text=""),
                TableCell(text="400.00"),
            ]
        ),
        TableRow(
            cells=[
                TableCell(text="Paper"),
                TableCell(text="n/a"),
                TableCell(text="500.00"),
            ]
        ),
    ]
    return result


def all_fills():
    return [
        {
            "kind": "table_cell",
            "page": 1,
            "table_id": "t1",
            "row": 1,
            "column": 1,
            "method": "mean",
        },
        {
            "kind": "table_cell",
            "page": 1,
            "table_id": "t1",
            "row": 2,
            "column": 2,
            "method": "linear_interpolation",
        },
        {
            "kind": "table_cell",
            "page": 1,
            "table_id": "t1",
            "row": 3,
            "column": 1,
            "method": "manual",
            "value": "25",
        },
        {
            "kind": "table_cell",
            "page": 1,
            "table_id": "t1",
            "row": 4,
            "column": 1,
            "method": "forward_fill",
        },
    ]


def test_detects_missing_numeric_table_values_with_suggestions():
    result = numeric_result()

    groups = detect_missing_numeric_values(result)

    assert [group["id"] for group in groups] == [
        "table:1:t1:1",
        "table:1:t1:2",
    ]
    units, amount = groups
    assert units["label"] == "Units"
    assert units["data_type"] == "integer"
    assert units["present_count"] == 2
    assert units["missing_count"] == 3
    assert units["stats_display"]["mean"] == "20"
    assert units["stats_display"]["median"] == "20"
    assert units["stats_display"]["mode"] == "10"

    missing = {item["row"]: item for item in units["missing"]}
    assert missing[1]["current"] == ""
    assert missing[4]["current"] == "n/a"
    suggestions = {
        item["method"]: item for item in missing[1]["suggestions"]
    }
    assert suggestions["recommended"]["based_on"] == "linear_interpolation"
    assert suggestions["recommended"]["value"] == "20"
    assert suggestions["mean"]["value"] == "20"
    assert suggestions["median"]["value"] == "20"
    assert suggestions["mode"]["value"] == "10"
    assert suggestions["linear_interpolation"]["value"] == "20"
    assert suggestions["forward_fill"]["value"] == "10"
    assert suggestions["backward_fill"]["value"] == "30"

    tail = {item["method"]: item for item in missing[4]["suggestions"]}
    assert tail["recommended"]["based_on"] == "forward_fill"
    assert tail["recommended"]["value"] == "30"
    assert "backward_fill" not in tail

    assert amount["data_type"] == "decimal"
    assert amount["missing_count"] == 1
    assert amount["stats_display"] == {
        "mean": "300.00",
        "median": "300.00",
        "mode": "100.00",
        "min": "100.00",
        "max": "500.00",
    }
    amount_suggestions = {
        item["method"]: item for item in amount["missing"][0]["suggestions"]
    }
    assert amount_suggestions["mean"]["value"] == "300.00"
    assert amount_suggestions["mode"]["value"] == "100.00"
    assert amount_suggestions["linear_interpolation"]["value"] == "300.00"
    assert amount_suggestions["forward_fill"]["value"] == "200.00"
    assert amount_suggestions["backward_fill"]["value"] == "400.00"

    # Detection alone never changes the extracted result.
    table = result.pages[0].tables[0]
    assert table.rows[1].cells[1].text == ""
    assert table.rows[4].cells[1].text == "n/a"
    assert detect_missing_numeric_values(make_result()) == []


def test_skips_identifier_columns_and_all_missing_columns():
    result = make_result()
    table = result.pages[0].tables[0]
    table.headers = ["Item", "Order ID", "Amount"]
    table.rows = [
        TableRow(
            cells=[
                TableCell(text="Pen"),
                TableCell(text="1001"),
                TableCell(text="10.00"),
            ]
        ),
        TableRow(
            cells=[
                TableCell(text="Ink"),
                TableCell(text=""),
                TableCell(text="20.00"),
            ]
        ),
    ]
    assert detect_missing_numeric_values(result) == []

    table.headers = ["Item", "Blank Amount", "Amount"]
    table.rows = [
        TableRow(
            cells=[
                TableCell(text="Pen"),
                TableCell(text=""),
                TableCell(text="10.00"),
            ]
        ),
        TableRow(
            cells=[
                TableCell(text="Ink"),
                TableCell(text=""),
                TableCell(text="20.00"),
            ]
        ),
    ]
    assert detect_missing_numeric_values(result) == []


def test_detects_missing_numeric_fields_across_pages():
    result = make_result(pages=2)
    total = next(
        field for field in result.pages[1].fields if field.key == "total"
    )
    total.value = None
    total.raw_value = ""
    total.flags = []

    groups = detect_missing_numeric_values(result)

    field_group = next(group for group in groups if group["kind"] == "field")
    assert field_group["key"] == "total"
    assert field_group["missing_count"] == 1
    assert field_group["present_count"] == 1
    entry = field_group["missing"][0]
    assert entry["page"] == 2
    suggestions = {item["method"]: item for item in entry["suggestions"]}
    assert suggestions["recommended"]["value"] == "1240.50"
    assert suggestions["recommended"]["based_on"] == "forward_fill"
    assert suggestions["mean"]["value"] == "1240.50"
    assert suggestions["median"]["value"] == "1240.50"
    assert suggestions["mode"]["value"] == "1240.50"


def test_apply_fills_supports_statistics_and_manual_entry():
    result = numeric_result()

    applied = apply_fills(result, all_fills())

    table = result.pages[0].tables[0]
    assert table.rows[1].cells[1].text == "20"
    assert table.rows[2].cells[2].text == "300.00"
    assert table.rows[3].cells[1].text == "25"
    assert table.rows[4].cells[1].text == "30"
    assert len(applied) == 4
    assert applied[0]["method"] == "mean"
    assert applied[0]["source"] == "ai_assisted_statistics"
    assert applied[0]["filled_value"] == "20"
    assert applied[0]["original_value"] == ""
    assert "Units" in applied[0]["location"]
    assert applied[1]["method"] == "linear_interpolation"
    assert applied[1]["filled_value"] == "300.00"
    assert applied[2]["method"] == "manual"
    assert applied[2]["source"] == "manual_user"
    assert applied[2]["numeric_value"] == 25
    assert detect_missing_numeric_values(result) == []


def test_apply_field_fill_marks_imputed_flag():
    result = make_result(pages=2)
    total = next(
        field for field in result.pages[1].fields if field.key == "total"
    )
    total.value = None
    total.raw_value = ""
    total.flags = []

    applied = apply_fills(
        result,
        [{"kind": "field", "page": 2, "key": "total", "method": "median"}],
    )

    assert total.value == 1240.5
    assert "imputed" in total.flags
    assert applied[0]["kind"] == "field"
    assert applied[0]["field_label"] == "Total"
    assert applied[0]["filled_value"] == "1240.50"
    assert applied[0]["source"] == "ai_assisted_statistics"
    assert detect_missing_numeric_values(result) == []


@pytest.mark.parametrize(
    ("fill", "message"),
    [
        (
            {
                "kind": "table_cell",
                "page": 1,
                "table_id": "t1",
                "row": 1,
                "column": 1,
                "method": "manual",
                "value": "abc",
            },
            "numeric value",
        ),
        (
            {
                "kind": "table_cell",
                "page": 1,
                "table_id": "t1",
                "row": 1,
                "column": 1,
                "method": "magic",
            },
            "Unknown fill method",
        ),
        (
            {
                "kind": "table_cell",
                "page": 1,
                "table_id": "t1",
                "row": 0,
                "column": 1,
                "method": "mean",
            },
            "not missing",
        ),
        (
            {
                "kind": "table_cell",
                "page": 1,
                "table_id": "missing",
                "row": 1,
                "column": 1,
                "method": "mean",
            },
            "table was not found",
        ),
        (
            {
                "kind": "field",
                "page": 1,
                "key": "invoice_no",
                "method": "mean",
            },
            "Only numeric fields",
        ),
        (
            {
                "kind": "field",
                "page": 1,
                "key": "total",
                "method": "mean",
            },
            "not missing",
        ),
    ],
)
def test_apply_fills_rejects_invalid_requests(fill, message):
    result = numeric_result()
    with pytest.raises(ImputationError, match=message):
        apply_fills(result, [fill])


def test_imputation_sidecar_round_trip_and_pruning(tmp_path):
    result = numeric_result()
    apply_fills(result, all_fills())
    records = [
        {
            "kind": "table_cell",
            "page": 1,
            "table_id": "t1",
            "row": 1,
            "column": 1,
            "filled_value": "20",
        },
        {
            "kind": "table_cell",
            "page": 1,
            "table_id": "t1",
            "row": 2,
            "column": 2,
            "filled_value": "300.00",
        },
    ]
    write_imputations(tmp_path, "job1", records)
    assert load_imputations(tmp_path, "job1") == records
    assert prune_stale_imputations(result, records) == records

    merged = merge_imputations(
        records[:1],
        [
            {
                "kind": "table_cell",
                "page": 1,
                "table_id": "t1",
                "row": 1,
                "column": 1,
                "filled_value": "21",
            }
        ],
    )
    assert len(merged) == 1
    assert merged[0]["filled_value"] == "21"

    result.pages[0].tables[0].rows[2].cells[2].text = "301.00"
    assert [record["row"] for record in prune_stale_imputations(result, records)] == [1]

    write_imputations(tmp_path, "job1", [])
    assert not (tmp_path / "results" / "job1.imputations.json").exists()


def test_validate_payload_and_imputation_endpoint_expose_missing_values(client, app):
    result = numeric_result()
    seed_result(app, result)

    response = client.get(f"/api/jobs/{result.job_id}/validate")
    assert response.status_code == 200
    payload = response.get_json()
    assert [group["id"] for group in payload["missing_values"]] == [
        "table:1:t1:1",
        "table:1:t1:2",
    ]
    assert payload["imputations"] == []
    assert payload["missing_values"][0]["missing"][0]["suggestions"]

    detail = client.get(f"/api/jobs/{result.job_id}/imputation")
    assert detail.status_code == 200
    detail_payload = detail.get_json()
    assert detail_payload["job_id"] == result.job_id
    assert len(detail_payload["missing_values"]) == 2


def test_apply_imputation_endpoint_persists_and_requires_csrf(client, app):
    result = numeric_result()
    seed_result(app, result)
    url = f"/api/jobs/{result.job_id}/imputation"

    missing_csrf = client.post(url, json={"fills": all_fills()})
    assert missing_csrf.status_code == 403

    token = csrf_token(client)
    response = client.post(
        url,
        json={"fills": all_fills()},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert len(payload["applied"]) == 4
    assert payload["missing_values"] == []
    assert [record["method"] for record in payload["imputations"]] == [
        "mean",
        "linear_interpolation",
        "manual",
        "forward_fill",
    ]

    with app.app_context():
        job = get_job(result.job_id)
        assert job is not None
        stored = load_result(app.config["DATA_DIR"], job)
    assert stored is not None
    table = stored.pages[0].tables[0]
    assert table.rows[1].cells[1].text == "20"
    assert table.rows[2].cells[2].text == "300.00"
    assert table.rows[3].cells[1].text == "25"
    assert table.rows[4].cells[1].text == "30"

    sidecar = (
        Path(app.config["DATA_DIR"]) / "results" / f"{result.job_id}.imputations.json"
    )
    assert sidecar.is_file()
    records = json.loads(sidecar.read_text(encoding="utf-8"))
    assert len(records) == 4
    assert records[2]["source"] == "manual_user"


def test_apply_imputation_endpoint_rejects_invalid_fill_without_writing(client, app):
    result = numeric_result()
    seed_result(app, result)
    token = csrf_token(client)
    response = client.post(
        f"/api/jobs/{result.job_id}/imputation",
        json={
            "fills": [
                {
                    "kind": "table_cell",
                    "page": 1,
                    "table_id": "t1",
                    "row": 1,
                    "column": 1,
                    "method": "manual",
                    "value": "not a number",
                }
            ]
        },
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400
    assert "numeric value" in response.get_json()["error"]

    with app.app_context():
        stored = load_result(app.config["DATA_DIR"], get_job(result.job_id))
    assert stored is not None
    assert stored.pages[0].tables[0].rows[1].cells[1].text == ""
    sidecar = (
        Path(app.config["DATA_DIR"]) / "results" / f"{result.job_id}.imputations.json"
    )
    assert not sidecar.exists()


def test_records_edit_prunes_stale_imputation_and_keeps_unchanged_markers(
    client, app
):
    result = numeric_result()
    seed_result(app, result)
    token = csrf_token(client)
    response = client.post(
        f"/api/jobs/{result.job_id}/imputation",
        json={"fills": all_fills()},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert len(response.get_json()["imputations"]) == 4

    # Re-saving every current cell unchanged keeps all imputation markers.
    unchanged = client.put(
        f"/api/jobs/{result.job_id}/records",
        json={
            "cells": [
                {
                    "page": 1,
                    "table_id": "t1",
                    "row": 1,
                    "column": 1,
                    "text": "20",
                },
                {
                    "page": 1,
                    "table_id": "t1",
                    "row": 2,
                    "column": 2,
                    "text": "300.00",
                },
                {
                    "page": 1,
                    "table_id": "t1",
                    "row": 3,
                    "column": 1,
                    "text": "25",
                },
                {
                    "page": 1,
                    "table_id": "t1",
                    "row": 4,
                    "column": 1,
                    "text": "30",
                },
            ]
        },
        headers={"X-CSRF-Token": token},
    )
    assert unchanged.status_code == 200
    assert len(unchanged.get_json()["imputations"]) == 4

    edited = client.put(
        f"/api/jobs/{result.job_id}/records",
        json={
            "cells": [
                {
                    "page": 1,
                    "table_id": "t1",
                    "row": 1,
                    "column": 1,
                    "text": "22",
                }
            ]
        },
        headers={"X-CSRF-Token": token},
    )
    assert edited.status_code == 200
    payload = edited.get_json()
    assert len(payload["imputations"]) == 3
    assert all(record["row"] != 1 for record in payload["imputations"])


def test_field_imputation_stays_marked_until_user_changes_it(client, app):
    result = make_result(pages=2)
    total = next(
        field for field in result.pages[1].fields if field.key == "total"
    )
    total.value = None
    total.raw_value = ""
    total.flags = []
    seed_result(app, result)
    token = csrf_token(client)

    filled = client.post(
        f"/api/jobs/{result.job_id}/imputation",
        json={
            "fills": [
                {"kind": "field", "page": 2, "key": "total", "method": "median"}
            ]
        },
        headers={"X-CSRF-Token": token},
    )
    assert filled.status_code == 200
    assert len(filled.get_json()["imputations"]) == 1

    unchanged = client.put(
        f"/api/jobs/{result.job_id}/records",
        json={"fields": [{"page": 2, "key": "total", "value": "1240.5"}]},
        headers={"X-CSRF-Token": token},
    )
    assert unchanged.status_code == 200
    assert len(unchanged.get_json()["imputations"]) == 1

    edited = client.put(
        f"/api/jobs/{result.job_id}/records",
        json={"fields": [{"page": 2, "key": "total", "value": "999.99"}]},
        headers={"X-CSRF-Token": token},
    )
    assert edited.status_code == 200
    assert edited.get_json()["imputations"] == []
    with app.app_context():
        stored = load_result(app.config["DATA_DIR"], get_job(result.job_id))
    assert stored is not None
    stored_total = next(
        field for field in stored.pages[1].fields if field.key == "total"
    )
    assert stored_total.value == 999.99
    assert "imputed" not in stored_total.flags
    assert "manually_edited" in stored_total.flags


def test_export_includes_filled_values_sheet_after_imputation(client, app):
    result = numeric_result()
    seed_result(app, result)
    token = csrf_token(client)
    applied = client.post(
        f"/api/jobs/{result.job_id}/imputation",
        json={"fills": all_fills()},
        headers={"X-CSRF-Token": token},
    )
    assert applied.status_code == 200

    response = client.get(f"/api/jobs/{result.job_id}/export.xlsx")
    assert response.status_code == 200
    workbook = load_workbook(io.BytesIO(response.data))
    assert "Filled Values" in workbook.sheetnames
    sheet = workbook["Filled Values"]
    assert sheet["A1"].value == "Source File"
    assert sheet.max_row == 5
    sources = {sheet.cell(row=row, column=5).value for row in range(2, 6)}
    assert sources == {"Manual entry", "AI-assisted statistics"}
    assert sheet["G2"].fill.fill_type == "solid"


def test_review_page_has_missing_numeric_values_panel(client, app):
    result = numeric_result()
    seed_result(app, result)
    response = client.get(f"/jobs/{result.job_id}/review")
    assert response.status_code == 200
    html = response.get_data(as_text=True)
    assert "Missing numeric values" in html
    assert "data-imputation-panel" in html
    assert "Nothing is filled until you apply it" in html
