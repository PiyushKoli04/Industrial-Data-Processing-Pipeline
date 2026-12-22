from __future__ import annotations

from typing import Any

from schemas import (
    DocumentResult,
    FieldValue,
    PageResult,
    SourceRef,
    Table,
    TableCell,
    TableRow,
)
from services.schema_builder import suggest_schema


def _field(
    key: str,
    label: str,
    raw_value: str,
    value: Any,
    data_type: str = "text",
) -> FieldValue:
    return FieldValue(
        key=key,
        label=label,
        raw_value=raw_value,
        value=value,
        data_type=data_type,
        confidence=0.97,
        source=SourceRef(page=1, bbox=(40, 40, 240, 60)),
    )


def _table(
    table_id: str,
    headers: list[str],
    rows: list[list[str]],
) -> Table:
    return Table(
        table_id=table_id,
        bbox=(40, 200, 560, 420),
        headers=headers,
        rows=[
            TableRow(
                cells=[
                    TableCell(text=text, bbox=(50, 210, 150, 230), confidence=0.96)
                    for text in row
                ]
            )
            for row in rows
        ],
    )


def _result(
    *,
    fields: list[FieldValue] | None = None,
    tables: list[Table] | None = None,
) -> DocumentResult:
    page = PageResult(
        page_number=1,
        width=600,
        height=800,
        fields=fields or [],
        tables=tables or [],
    )
    return DocumentResult(
        job_id="c" * 32,
        file_name="sample.pdf",
        pages=[page],
    )


def _sheet_headers(schema) -> dict[str, list[str]]:
    return {
        sheet.name: [column.header for column in sheet.columns]
        for sheet in schema.sheets
    }


def test_noisy_invoice_layout_table_is_dropped_from_the_schema():
    result = _result(
        fields=[
            _field("invoice_no", "Invoice No", "INV-2026-0418", "INV-2026-0418."),
            _field("subtotal", "Subtotal", "$2,400.00", 2400.0, "decimal"),
            _field("tax", "Tax", "$240.00", 240.0, "decimal"),
            _field("total", "Total", "$2,640.00", 2640.0, "decimal"),
            _field("email", "Email", "billing@example.com", "billing@example.com"),
        ],
        tables=[
            _table(
                "t1",
                ["INVOICE", "Column 2", "Invoice #: INV-2026-0418"],
                [
                    ["", "", "Date: December 16, 2026"],
                    ["FROM", "BILL TO", ""],
                    ["Northstar Design Studio", "Harborview Retail Group", ""],
                    ["412 Mercer Street", "880 Waterfront Avenue", ""],
                ],
            )
        ],
    )

    schema = suggest_schema(result)
    assert schema is not None
    assert list(_sheet_headers(schema)) == ["Extracted data"]
    assert "Column 2" not in [
        column.header for sheet in schema.sheets for column in sheet.columns
    ]


def test_table_schema_drops_placeholder_duplicate_and_empty_columns():
    result = _result(
        tables=[
            _table(
                "t1",
                ["Item", "Column 2", "Amount", "Amount", "Notes", ""],
                [
                    ["Notebook", "blue", "40.00", "40.00", "", ""],
                    ["Shipping", "", "10.00", "10.00", "", ""],
                    ["Support", "", "25.00", "25.00", "", ""],
                ],
            )
        ]
    )

    schema = suggest_schema(result)
    assert schema is not None
    assert list(_sheet_headers(schema)) == ["Table 1"]
    table_sheet = schema.sheets[0]
    assert [column.header for column in table_sheet.columns] == [
        "Source File",
        "Source Page",
        "Item",
        "Amount",
    ]
    assert [column.key for column in table_sheet.columns] == [
        "source_file",
        "source_page",
        "item",
        "amount",
    ]


def test_table_heavy_document_picks_the_main_table_and_drops_minor_noise():
    result = _result(
        tables=[
            _table(
                "t1",
                ["Category", "Name", "Vendor", "Date", "Version", "Size", "Action"],
                [
                    ["Drivers", "VGA Driver", "Acer", "2026-01-02", "1.0", "12 MB", "Download"],
                    ["Drivers", "Audio Driver", "Realtek", "2025-11-18", "2.4", "8 MB", "Download"],
                    ["BIOS", "System BIOS", "Acer", "2025-09-30", "1.12", "4 MB", "Download"],
                ],
            ),
            _table(
                "t2",
                ["Footer", "Column 2", "Column 3"],
                [
                    ["Copyright", "2026", "Acer"],
                    ["Links", "", ""],
                ],
            ),
        ]
    )

    schema = suggest_schema(result)
    assert schema is not None
    assert list(_sheet_headers(schema)) == ["Table 1"]
    assert _sheet_headers(schema)["Table 1"] == [
        "Source File",
        "Source Page",
        "Category",
        "Name",
        "Vendor",
        "Date",
        "Version",
        "Size",
        "Action",
    ]


def test_fields_stay_when_a_strong_main_table_exists():
    result = _result(
        fields=[
            _field("invoice_no", "Invoice No", "1042", "1042"),
            _field("total", "Total", "120.00", 120.0, "decimal"),
        ],
        tables=[
            _table(
                "t1",
                ["Item", "Quantity", "Total"],
                [
                    ["Notebook", "2", "40.00"],
                    ["Shipping", "1", "10.00"],
                ],
            )
        ],
    )

    schema = suggest_schema(result)
    assert schema is not None
    assert list(_sheet_headers(schema)) == ["Extracted data", "Table 1"]


def test_field_sheet_omits_fields_without_a_value():
    result = _result(
        fields=[
            _field("invoice_no", "Invoice No", "1042", "1042"),
            _field("email", "Email", "", None),
        ]
    )

    schema = suggest_schema(result)
    assert schema is not None
    assert list(_sheet_headers(schema)) == ["Extracted data"]
    assert [
        column.header for column in schema.sheets[0].columns
    ] == ["Source File", "Source Page", "Invoice No"]
