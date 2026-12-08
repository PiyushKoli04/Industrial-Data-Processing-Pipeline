from __future__ import annotations

from datetime import date, datetime

from openpyxl import load_workbook

from services.excel_generator import build_workbook, export_workbook
from services.schema_builder import suggest_schema
from services.validation import validate_result
from tests.phase2_fixtures import make_result


def report_for(result, schema):
    report = validate_result(result, schema)
    return {
        "records": report.records,
        "issues": report.issues,
        "summary": report.summary(),
    }


def test_export_writes_typed_values_and_review_sheet(tmp_path):
    result = make_result()
    schema = suggest_schema(result)
    assert schema is not None
    report = report_for(result, schema)

    path = export_workbook(tmp_path / "export.xlsx", result, schema, report)
    assert path.is_file()
    workbook = load_workbook(path)

    assert workbook.sheetnames == ["Extracted data", "Table 1", "Review Required"]
    fields = workbook["Extracted data"]
    table = workbook["Table 1"]
    review = workbook["Review Required"]

    assert fields["A1"].value == "Source File"
    assert fields["A1"].font.bold is True
    assert fields["A1"].fill.fill_type == "solid"
    assert fields.freeze_panes == "A2"
    assert fields.auto_filter.ref == "A1:F2"

    assert fields["A2"].value == "invoice_0042.pdf"
    assert fields["A2"].number_format == "@"
    assert fields["B2"].value == 1
    assert fields["B2"].number_format == "#,##0"
    assert fields["C2"].value == "0042"
    assert isinstance(fields["C2"].value, str)
    assert fields["C2"].number_format == "@"
    date_value = fields["D2"].value
    if isinstance(date_value, datetime):
        date_value = date_value.date()
    assert date_value == date(2026, 4, 12)
    assert fields["D2"].number_format == "yyyy-mm-dd"
    assert fields["E2"].value == 1240.5
    assert fields["E2"].number_format == "#,##0.00"

    assert table.freeze_panes == "A2"
    assert table.auto_filter.ref == "A1:E3"
    assert table["D2"].value == 2
    assert table["D2"].number_format == "#,##0"
    assert table["E2"].value == 40.0
    assert table["E2"].number_format == "#,##0.00"
    assert table["E2"].fill.fgColor.rgb.endswith("FFE1B5")
    assert table["E2"].comment is not None
    assert "Low confidence" in table["E2"].comment.text

    assert review["A1"].value == "Source File"
    assert review.max_row >= 2
    assert any(
        review.cell(row=row, column=5).value == "Amount"
        for row in range(2, review.max_row + 1)
    )
    assert any(
        review.cell(row=row, column=8).number_format == "0.0%"
        for row in range(2, review.max_row + 1)
    )


def test_export_omits_review_sheet_when_there_are_no_issues(tmp_path):
    result = make_result()
    for field in result.pages[0].fields:
        field.confidence = 0.98
        field.flags = []
    for row in result.pages[0].tables[0].rows:
        for cell in row.cells:
            cell.confidence = 0.98

    schema = suggest_schema(result)
    assert schema is not None
    report = report_for(result, schema)
    assert report["summary"]["warnings"] == 0
    assert report["summary"]["errors"] == 0

    workbook = build_workbook(result, schema, report)
    assert "Review Required" not in workbook.sheetnames
    assert workbook.sheetnames == ["Extracted data", "Table 1"]


def test_export_keeps_identifiers_as_text_with_leading_zeros(tmp_path):
    result = make_result()
    schema = suggest_schema(result)
    assert schema is not None
    report = report_for(result, schema)
    path = export_workbook(tmp_path / "ids.xlsx", result, schema, report)
    workbook = load_workbook(path)
    invoice_value = workbook["Extracted data"]["C2"].value
    assert invoice_value == "0042"
    assert isinstance(invoice_value, str)


def test_workbook_title_and_creator_are_set(tmp_path):
    result = make_result()
    schema = suggest_schema(result)
    assert schema is not None
    workbook = build_workbook(result, schema, report_for(result, schema))
    assert workbook.properties.creator == "DocuSheet"
    assert result.file_name in workbook.properties.title
