from __future__ import annotations

import pytest
from pydantic import ValidationError

from schemas import (
    ColumnSource,
    ColumnSpec,
    DocumentResult,
    DocumentType,
    FieldValue,
    OutputSchema,
    PageResult,
    SheetSpec,
    SourceRef,
    Table,
    TableCell,
    TableRow,
    Word,
)


def valid_result() -> DocumentResult:
    return DocumentResult(
        job_id="job-123",
        file_name="receipt_01.pdf",
        document_type=DocumentType(label="receipt", confidence=0.96),
        pages=[
            PageResult(
                page_number=1,
                width=2480,
                height=3508,
                text="Example Store INV-1042",
                words=[Word(text="INV-1042", bbox=(120, 80, 310, 115), confidence=0.97)],
                fields=[
                    FieldValue(
                        key="invoice_no",
                        label="Invoice No",
                        raw_value="INV-1042",
                        value="INV-1042",
                        data_type="text",
                        confidence=0.97,
                        source=SourceRef(page=1, bbox=(120, 80, 310, 115)),
                    )
                ],
                tables=[
                    Table(
                        table_id="t1",
                        headers=["Item", "Total"],
                        rows=[TableRow(cells=[TableCell(text="Notebook"), TableCell(text="120")])],
                    )
                ],
            )
        ],
    )


def valid_schema() -> OutputSchema:
    return OutputSchema(
        sheets=[
            SheetSpec(
                name="Receipts",
                record_mode="document",
                columns=[
                    ColumnSpec(
                        key="invoice_no",
                        header="Invoice Number",
                        type="text",
                        source=ColumnSource(kind="field", field_key="invoice_no"),
                        required=True,
                    ),
                    ColumnSpec(
                        key="total",
                        header="Total",
                        type="decimal",
                        source=ColumnSource(kind="table_column", table_id="t1", header="Total"),
                    ),
                ],
            )
        ]
    )


def test_document_result_round_trip():
    result = valid_result()
    payload = result.model_dump_json()
    restored = DocumentResult.model_validate_json(payload)
    assert restored == result
    assert restored.pages[0].fields[0].source.bbox == (120, 80, 310, 115)


def test_confidence_must_be_between_zero_and_one():
    with pytest.raises(ValidationError):
        FieldValue(key="total", label="Total", confidence=1.2)


def test_bbox_must_be_ordered():
    with pytest.raises(ValidationError):
        Word(text="bad", bbox=(10, 10, 5, 20), confidence=0.9)


def test_bbox_must_not_be_negative():
    with pytest.raises(ValidationError):
        SourceRef(page=1, bbox=(-1, 0, 10, 10))


def test_duplicate_page_numbers_rejected():
    page = PageResult(page_number=1, width=100, height=100)
    with pytest.raises(ValidationError):
        DocumentResult(job_id="job", file_name="file.pdf", pages=[page, page])


def test_extra_fields_rejected():
    with pytest.raises(ValidationError):
        DocumentResult(job_id="job", file_name="file.pdf", unexpected=True)


def test_output_schema_round_trip():
    schema = valid_schema()
    restored = OutputSchema.model_validate_json(schema.model_dump_json())
    assert restored == schema
    assert restored.sheets[0].columns[0].source.field_key == "invoice_no"


def test_field_column_requires_field_key():
    with pytest.raises(ValidationError):
        ColumnSource(kind="field")


def test_table_column_requires_table_and_header():
    with pytest.raises(ValidationError):
        ColumnSource(kind="table_column", table_id="t1")
    with pytest.raises(ValidationError):
        ColumnSource(kind="table_column", header="Total")


def test_constant_column_requires_value():
    with pytest.raises(ValidationError):
        ColumnSource(kind="constant")


def test_duplicate_headers_rejected():
    with pytest.raises(ValidationError):
        SheetSpec(
            name="Sheet",
            columns=[
                ColumnSpec(key="a", header="Same", type="text", source=ColumnSource(kind="blank")),
                ColumnSpec(key="b", header="same", type="text", source=ColumnSource(kind="blank")),
            ],
        )


def test_duplicate_sheet_names_rejected():
    sheet = SheetSpec(
        name="Data",
        columns=[ColumnSpec(key="a", header="A", type="text", source=ColumnSource(kind="blank"))],
    )
    with pytest.raises(ValidationError):
        OutputSchema(sheets=[sheet, sheet])


def test_invalid_sheet_name_characters_rejected():
    with pytest.raises(ValidationError):
        SheetSpec(
            name="Bad[Name]",
            columns=[ColumnSpec(key="a", header="A", type="text", source=ColumnSource(kind="blank"))],
        )
