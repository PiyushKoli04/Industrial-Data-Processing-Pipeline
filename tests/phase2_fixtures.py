from __future__ import annotations

from datetime import date
from pathlib import Path
from typing import Any

from db import get_job, update_job
from schemas import (
    ColumnSource,
    ColumnSpec,
    DocumentResult,
    FieldValue,
    OutputSchema,
    PageResult,
    SheetSpec,
    SourceRef,
    Table,
    TableCell,
    TableRow,
)
from services.results import write_result
from services.schema_builder import suggest_schema


def field(
    key: str,
    label: str,
    raw_value: str,
    value: Any,
    data_type: str,
    confidence: float = 0.97,
    page: int = 1,
    flags: list[str] | None = None,
) -> FieldValue:
    return FieldValue(
        key=key,
        label=label,
        raw_value=raw_value,
        value=value,
        data_type=data_type,
        confidence=confidence,
        source=SourceRef(page=page, bbox=(40, 40, 240, 60)),
        flags=flags or [],
    )


def table(page: int = 1) -> Table:
    return Table(
        table_id="t1",
        bbox=(40, 200, 560, 320),
        headers=["Item", "Quantity", "Amount"],
        rows=[
            TableRow(
                cells=[
                    TableCell(
                        text=f"Notebook p{page}",
                        bbox=(50, 210, 150, 230),
                        confidence=0.58,
                    ),
                    TableCell(
                        text="2", bbox=(260, 210, 275, 230), confidence=0.96
                    ),
                    TableCell(
                        text="40.00", bbox=(380, 210, 430, 230), confidence=0.57
                    ),
                ]
            ),
            TableRow(
                cells=[
                    TableCell(
                        text=f"Shipping p{page}",
                        bbox=(50, 250, 150, 270),
                        confidence=0.98,
                    ),
                    TableCell(
                        text="1", bbox=(260, 250, 275, 270), confidence=0.98
                    ),
                    TableCell(
                        text="10.00", bbox=(380, 250, 430, 270), confidence=0.98
                    ),
                ]
            ),
        ],
    )


def make_result(
    job_id: str = "a" * 32,
    file_name: str = "invoice_0042.pdf",
    pages: int = 1,
    with_schema: bool = True,
) -> DocumentResult:
    page_results = []
    for number in range(1, pages + 1):
        page_results.append(
            PageResult(
                page_number=number,
                width=600,
                height=800,
                fields=[
                    field(
                        "invoice_no",
                        "Invoice No",
                        "0042",
                        "0042",
                        "text",
                        page=number,
                    ),
                    field(
                        "invoice_date",
                        "Invoice Date",
                        "12/04/2026",
                        "2026-04-12",
                        "date",
                        page=number,
                    ),
                    field(
                        "total",
                        "Total",
                        "1,240.50",
                        1240.5,
                        "decimal",
                        page=number,
                    ),
                    field(
                        "customer_name",
                        "Customer",
                        "Acme Traders",
                        "Acme Traders",
                        "text",
                        confidence=0.4,
                        page=number,
                        flags=["low_confidence"],
                    ),
                ],
                tables=[table(number)],
            )
        )

    result = DocumentResult(job_id=job_id, file_name=file_name, pages=page_results)
    if with_schema:
        result.proposed_schema = suggest_schema(result)
    return result


def seed_result(app, result: DocumentResult, status: str = "review") -> dict[str, Any]:
    """Write a result JSON file and point the seeded job at it."""
    result_path = f"results/{result.job_id}.json"
    with app.app_context():
        write_result(app.config["DATA_DIR"], {"result_path": result_path}, result)
        update_job(
            result.job_id,
            status=status,
            progress=100,
            result_path=result_path,
            pages=len(result.pages),
            confidence=0.9,
        )
        job = get_job(result.job_id)
        assert job is not None
        return job


def result_file(app, result: DocumentResult) -> Path:
    return Path(app.config["DATA_DIR"]) / "results" / f"{result.job_id}.json"


def custom_schema() -> OutputSchema:
    return OutputSchema(
        sheets=[
            SheetSpec(
                name="Invoices",
                record_mode="document",
                columns=[
                    ColumnSpec(
                        key="source_file",
                        header="Source File",
                        type="text",
                        source=ColumnSource(kind="blank"),
                    ),
                    ColumnSpec(
                        key="source_page",
                        header="Source Page",
                        type="integer",
                        source=ColumnSource(kind="blank"),
                    ),
                    ColumnSpec(
                        key="invoice_no",
                        header="Invoice Number",
                        type="text",
                        source=ColumnSource(kind="field", field_key="invoice_no"),
                        required=True,
                    ),
                    ColumnSpec(
                        key="invoice_date",
                        header="Invoice Date",
                        type="date",
                        source=ColumnSource(
                            kind="field", field_key="invoice_date"
                        ),
                    ),
                    ColumnSpec(
                        key="total",
                        header="Total",
                        type="decimal",
                        source=ColumnSource(kind="field", field_key="total"),
                    ),
                    ColumnSpec(
                        key="customer_name",
                        header="Customer",
                        type="text",
                        source=ColumnSource(
                            kind="field", field_key="customer_name"
                        ),
                    ),
                    ColumnSpec(
                        key="note",
                        header="Note",
                        type="text",
                        source=ColumnSource(kind="constant", value="Imported"),
                    ),
                    ColumnSpec(
                        key="blank",
                        header="Blank",
                        type="text",
                        source=ColumnSource(kind="blank"),
                    ),
                ],
            )
        ]
    )


def expected_date() -> date:
    return date(2026, 4, 12)
