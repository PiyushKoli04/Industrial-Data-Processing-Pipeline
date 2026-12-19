"""Golden-file check for the typed workbook output.

The expected JSON is deliberately checked in so a formatting regression fails
with a readable diff instead of only an assertion on one cell.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook

from services.excel_generator import export_workbook
from services.validation import validate_result
from tests.phase2_fixtures import custom_schema, make_result

GOLDEN = Path(__file__).parent / "golden" / "expected_invoice.json"


def _display(value):
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def test_export_matches_golden_workbook(tmp_path):
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))
    result = make_result()
    schema = custom_schema()
    report = validate_result(result, schema)
    path = export_workbook(
        tmp_path / "golden.xlsx",
        result,
        schema,
        {
            "records": report.records,
            "issues": report.issues,
            "summary": report.summary(),
        },
    )

    workbook = load_workbook(path)
    sheet = workbook[expected["sheet"]]
    headers = [
        sheet.cell(row=1, column=index).value
        for index in range(1, len(expected["headers"]) + 1)
    ]
    assert headers == expected["headers"]

    for row_number, expected_row in enumerate(expected["rows"], start=2):
        values = [
            _display(sheet.cell(row=row_number, column=index).value)
            for index in range(1, len(expected["headers"]) + 1)
        ]
        types = [type(value).__name__ for value in values]
        formats = [
            sheet.cell(row=row_number, column=index).number_format
            for index in range(1, len(expected["headers"]) + 1)
        ]
        assert values == expected_row["values"]
        assert types == expected_row["types"]
        assert formats == expected_row["number_formats"]

    workbook.close()
