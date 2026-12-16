from __future__ import annotations

from datetime import date, datetime

import pytest

from schemas import ColumnSource, ColumnSpec, FieldValue, OutputSchema, SheetSpec
from services.mapping import MappedCell, MappedRecord
from services.schema_builder import suggest_schema
from services.validation import (
    CoercionError,
    _infer_dayfirst,
    coerce_value,
    normalise_field_value,
    validate_result,
)
from tests.phase2_fixtures import custom_schema, make_result


@pytest.mark.parametrize(
    ("value", "data_type", "expected"),
    [
        ("1,240.50", "decimal", 1240.5),
        ("(12.00)", "decimal", -12.0),
        ("₹ 99.90", "decimal", 99.90),
        (" 42 ", "integer", 42),
        ("42.0", "integer", 42),
        ("0042", "text", "0042"),
        ("yes", "boolean", True),
        ("No", "boolean", False),
        ("1", "boolean", True),
        (date(2026, 4, 12), "date", date(2026, 4, 12)),
        ("2026-12-04", "date", date(2026, 12, 4)),
        ("12/04/2026", "date", date(2026, 4, 12)),
    ],
)
def test_coerce_value(value, data_type, expected):
    assert coerce_value(value, data_type) == expected


def test_coerce_value_respects_month_first_hint():
    assert coerce_value("9/12", "date", dayfirst=False) == date(2026, 9, 12)
    assert coerce_value("12/04/2026", "date", dayfirst=True) == date(2026, 4, 12)


def test_infer_dayfirst_detects_month_first_ledger_column():
    records = [
        MappedRecord("Table 1", index, {"date": MappedCell(value=value)})
        for index, value in enumerate(["9/12", "9/13", "9/19"], start=1)
    ]
    assert _infer_dayfirst(records, "date") is False


def test_infer_dayfirst_keeps_day_first_when_unambiguous():
    records = [
        MappedRecord("Table 1", 1, {"date": MappedCell(value="13/09")}),
        MappedRecord("Table 1", 2, {"date": MappedCell(value="14/09")}),
    ]
    assert _infer_dayfirst(records, "date") is True


@pytest.mark.parametrize(
    ("value", "data_type"),
    [
        ("42.5", "integer"),
        ("not a number", "decimal"),
        ("maybe", "boolean"),
        ("not a date", "date"),
        ("Notebook p1", "date"),
        ("1899-01-01", "date"),
    ],
)
def test_coerce_value_rejects_invalid_values(value, data_type):
    with pytest.raises(CoercionError):
        coerce_value(value, data_type)


def test_normalise_field_value_serialises_dates():
    assert normalise_field_value("12/04/2026", "date") == "2026-04-12"
    assert normalise_field_value(datetime(2026, 4, 12, 9, 30), "date") == "2026-04-12"
    assert normalise_field_value("0042", "text") == "0042"


def test_validation_records_types_and_reserved_columns():
    result = make_result()
    report = validate_result(result, custom_schema())
    assert len(report.records) == 1
    cells = report.records[0]["cells"]
    assert cells["invoice_no"]["value"] == "0042"
    assert cells["invoice_no"]["type"] == "text"
    assert cells["invoice_no"]["bbox"] == [40.0, 40.0, 240.0, 60.0]
    assert cells["invoice_date"]["value"] == "2026-04-12"
    assert cells["total"]["value"] == 1240.5
    assert cells["source_file"]["value"] == "invoice_0042.pdf"
    assert cells["source_page"]["value"] == 1
    assert cells["note"]["value"] == "Imported"
    assert cells["blank"]["value"] is None
    assert any(
        issue["reason"] == "low_confidence"
        and issue["column_key"] == "customer_name"
        for issue in report.issues
    )


def test_required_missing_value_is_an_error():
    result = make_result()
    result.pages[0].fields = [
        field
        for field in result.pages[0].fields
        if field.key != "invoice_no"
    ]
    schema = custom_schema()
    report = validate_result(result, schema)
    issues = [
        issue
        for issue in report.issues
        if issue["column_key"] == "invoice_no"
    ]
    assert any(issue["severity"] == "error" for issue in issues)
    assert report.error_count == 1


def test_invalid_type_reports_row_and_column():
    result = make_result()
    schema = OutputSchema(
        sheets=[
            SheetSpec(
                name="Data",
                columns=[
                    ColumnSpec(
                        key="total",
                        header="Total",
                        type="integer",
                        source=ColumnSource(kind="field", field_key="total"),
                    )
                ],
            )
        ]
    )
    report = validate_result(result, schema)
    assert report.error_count == 1
    issue = report.issues[0]
    assert issue["sheet"] == "Data"
    assert issue["row"] == 1
    assert issue["column_key"] == "total"
    assert "whole number" in issue["message"]
    assert report.records[0]["cells"]["total"]["flags"] == ["invalid_type"]


def test_duplicate_identifiers_are_flagged_but_not_errors():
    result = make_result(pages=2)
    schema = suggest_schema(result)
    assert schema is not None
    field_sheet = next(
        sheet for sheet in schema.sheets if sheet.name == "Extracted data"
    )
    page_sheet = field_sheet.model_copy(update={"record_mode": "page"})
    report = validate_result(result, OutputSchema(sheets=[page_sheet]))
    duplicate_issues = [
        issue for issue in report.issues if issue["reason"] == "duplicate_value"
    ]
    assert len(duplicate_issues) == 2
    assert all(issue["column_key"] == "invoice_no" for issue in duplicate_issues)
    assert report.error_count == 0
    for record in report.records:
        assert "duplicate_value" in record["cells"]["invoice_no"]["flags"]


def test_unique_identifiers_are_not_flagged_as_duplicates():
    result = make_result()
    schema = suggest_schema(result)
    assert schema is not None
    table_sheet = next(sheet for sheet in schema.sheets if sheet.name == "Table 1")
    columns = [
        column.model_copy(
            update={"key": "subject_code", "header": "Subject Code"}
        )
        if column.key == "item"
        else column
        for column in table_sheet.columns
    ]
    report = validate_result(
        result,
        OutputSchema(
            sheets=[table_sheet.model_copy(update={"columns": columns})]
        ),
    )
    duplicate_issues = [
        issue for issue in report.issues if issue["reason"] == "duplicate_value"
    ]
    assert duplicate_issues == []


def test_missing_table_mapping_produces_warning():
    result = make_result()
    schema = OutputSchema(
        sheets=[
            SheetSpec(
                name="Data",
                record_mode="page",
                columns=[
                    ColumnSpec(
                        key="item",
                        header="Item",
                        type="text",
                        source=ColumnSource(
                            kind="table_column", table_id="t9", header="Item"
                        ),
                    )
                ],
            )
        ]
    )
    report = validate_result(result, schema)
    issue = next(
        issue for issue in report.issues if issue["reason"] == "missing_table"
    )
    assert issue["severity"] == "warning"
    assert report.error_count == 0


def test_manually_edited_value_is_normalised_instead_of_raw_text():
    result = make_result()
    result.pages[0].fields = [
        field
        for field in result.pages[0].fields
        if field.key != "total"
    ]
    result.pages[0].fields.append(
        FieldValue(
            key="total",
            label="Total",
            raw_value="12O.00",
            value=130.0,
            data_type="decimal",
            confidence=0.4,
            flags=["low_confidence", "manually_edited"],
        )
    )
    report = validate_result(result, custom_schema())
    cell = report.records[0]["cells"]["total"]
    assert cell["value"] == 130.0
    assert cell["error"] is None
