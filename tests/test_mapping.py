from __future__ import annotations

from schemas import ColumnSource, ColumnSpec, FieldValue, OutputSchema, SheetSpec
from services.mapping import build_records
from services.schema_builder import suggest_schema
from tests.phase2_fixtures import custom_schema, make_result


def test_document_mode_maps_fields_constants_and_blank_columns():
    result = make_result()
    records = build_records(result, custom_schema())["Invoices"]
    assert len(records) == 1
    cells = records[0].cells
    assert cells["source_file"].value == "invoice_0042.pdf"
    assert cells["source_page"].value == 1
    assert cells["invoice_no"].value == "0042"
    assert cells["invoice_no"].confidence == 0.97
    assert cells["invoice_no"].bbox == (40, 40, 240, 60)
    assert cells["invoice_date"].value == "2026-04-12"
    assert cells["total"].value == 1240.5
    assert cells["note"].value == "Imported"
    assert cells["blank"].value is None


def test_page_mode_expands_table_rows_with_source_pages():
    result = make_result(pages=2)
    schema = suggest_schema(result)
    assert schema is not None
    table_sheet = next(sheet for sheet in schema.sheets if sheet.name == "Table 1")
    records = build_records(result, schema)[table_sheet.name]
    assert len(records) == 4
    assert [record.cells["source_page"].value for record in records] == [1, 1, 2, 2]
    assert [record.cells["item"].value for record in records] == [
        "Notebook p1",
        "Shipping p1",
        "Notebook p2",
        "Shipping p2",
    ]
    assert [record.cells["quantity"].value for record in records] == ["2", "1", "2", "1"]
    assert records[0].cells["amount"].confidence == 0.57
    assert records[0].cells["amount"].bbox == (380, 210, 430, 230)
    assert records[1].cells["amount"].bbox == (380, 250, 430, 270)


def test_document_mode_joins_table_column_values():
    result = make_result(pages=2)
    schema = suggest_schema(result)
    assert schema is not None
    table_sheet = next(sheet for sheet in schema.sheets if sheet.name == "Table 1")
    document_sheet = table_sheet.model_copy(update={"record_mode": "document"})
    records = build_records(result, OutputSchema(sheets=[document_sheet]))["Table 1"]
    assert len(records) == 1
    assert records[0].cells["item"].value == (
        "Notebook p1 | Shipping p1 | Notebook p2 | Shipping p2"
    )
    assert "multiple_table_rows" in records[0].cells["item"].flags


def test_page_mode_fields_produce_one_row_per_page():
    result = make_result(pages=2)
    schema = suggest_schema(result)
    assert schema is not None
    field_sheet = next(
        sheet for sheet in schema.sheets if sheet.name == "Extracted data"
    )
    page_sheet = field_sheet.model_copy(update={"record_mode": "page"})
    records = build_records(result, OutputSchema(sheets=[page_sheet]))["Extracted data"]
    assert len(records) == 2
    assert [record.cells["source_page"].value for record in records] == [1, 2]
    assert [record.cells["invoice_no"].value for record in records] == ["0042", "0042"]


def test_missing_table_and_column_are_flagged():
    result = make_result()
    base = suggest_schema(result)
    assert base is not None
    table_sheet = next(sheet for sheet in base.sheets if sheet.name == "Table 1")
    missing_table_columns = [
        column.model_copy(
            update={
                "source": column.source.model_copy(update={"table_id": "t9"}),
            }
        )
        for column in table_sheet.columns
        if column.source.kind == "table_column"
    ]
    missing_table_sheet = table_sheet.model_copy(
        update={"name": "Missing table", "columns": missing_table_columns}
    )
    records = build_records(
        result, OutputSchema(sheets=[missing_table_sheet])
    )["Missing table"]
    assert records[0].cells["item"].flags == ["missing_table"]

    missing_column_columns = [
        column.model_copy(
            update={
                "source": column.source.model_copy(update={"header": "Does not exist"}),
            }
        )
        for column in table_sheet.columns
        if column.source.kind == "table_column"
    ]
    missing_column_sheet = table_sheet.model_copy(
        update={"name": "Missing column", "columns": missing_column_columns}
    )
    records = build_records(
        result, OutputSchema(sheets=[missing_column_sheet])
    )["Missing column"]
    assert records[0].cells["item"].flags == ["missing_column"]


def test_manual_edit_and_clear_override_raw_text():
    result = make_result()
    result.pages[0].fields = [
        FieldValue(
            key="invoice_no",
            label="Invoice No",
            raw_value="OO42",
            value="0042",
            data_type="text",
            confidence=0.4,
            flags=["low_confidence", "manually_edited"],
        )
    ]
    schema = OutputSchema(
        sheets=[
            SheetSpec(
                name="Data",
                columns=[
                    ColumnSpec(
                        key="invoice_no",
                        header="Invoice No",
                        type="text",
                        source=ColumnSource(kind="field", field_key="invoice_no"),
                    )
                ],
            )
        ]
    )
    record = build_records(result, schema)["Data"][0]
    assert record.cells["invoice_no"].value == "0042"
    assert record.cells["invoice_no"].raw_value == "OO42"

    result.pages[0].fields[0].value = None
    record = build_records(result, schema)["Data"][0]
    assert record.cells["invoice_no"].value is None
    assert "cleared" in record.cells["invoice_no"].flags


def test_source_columns_can_be_removed_from_schema():
    result = make_result()
    schema = OutputSchema(
        sheets=[
            SheetSpec(
                name="Data",
                columns=[
                    ColumnSpec(
                        key="total",
                        header="Total",
                        type="decimal",
                        source=ColumnSource(kind="field", field_key="total"),
                    )
                ],
            )
        ]
    )
    record = build_records(result, schema)["Data"][0]
    assert set(record.cells) == {"total"}
