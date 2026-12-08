from __future__ import annotations

from datetime import date, datetime

from openpyxl import load_workbook

from schemas import DocumentResult, PageResult, Word
from services.excel_generator import export_workbook
from services.extraction import extract_page
from services.ingestion import ingest_document, validate_document_file
from services.schema_builder import suggest_schema
from services.validation import validate_result
from tests.helpers import make_text_pdf


def test_embedded_pdf_flows_from_ingestion_to_typed_workbook(tmp_path):
    pdf = make_text_pdf(tmp_path / "invoice.pdf")
    validate_document_file(pdf, "pdf", 10 * 1024 * 1024, max_pages=10)
    pages = ingest_document(pdf, "pdf", engine=None, dpi=200, max_pages=10)
    assert pages

    page_results = []
    for page in pages:
        words = [Word(**word) for word in page.words]
        extraction = extract_page(page.image, words, page.page_number)
        page_results.append(
            PageResult(
                page_number=page.page_number,
                width=page.width,
                height=page.height,
                text=page.text,
                words=words,
                fields=extraction.fields,
                tables=extraction.tables,
            )
        )

    result = DocumentResult(
        job_id="f" * 32, file_name=pdf.name, pages=page_results
    )
    result.proposed_schema = suggest_schema(result)
    schema = result.proposed_schema
    assert schema is not None

    fields = {field.key: field.value for field in result.pages[0].fields}
    assert fields["invoice_no"] == "1042"
    assert fields["invoice_date"] == "2026-12-04"
    assert fields["total"] == 120.0
    assert result.pages[0].tables[0].headers == ["Item", "Quantity", "Total"]

    report = validate_result(result, schema)
    assert report.error_count == 0
    assert report.warning_count == 0
    assert report.summary()["records"] == 3

    path = export_workbook(
        tmp_path / "invoice.xlsx",
        result,
        schema,
        {
            "records": report.records,
            "issues": report.issues,
            "summary": report.summary(),
        },
    )
    workbook = load_workbook(path)
    assert workbook.sheetnames == ["Extracted data", "Table 1"]

    data = workbook["Extracted data"]
    assert data["D2"].value == "1042"
    assert isinstance(data["D2"].value, str)
    date_value = data["C2"].value
    if isinstance(date_value, datetime):
        date_value = date_value.date()
    assert date_value == date(2026, 12, 4)
    assert data["E2"].value == 120.0

    table = workbook["Table 1"]
    assert table["C2"].value == "Notebook"
    assert table["D2"].value == 2
    assert table["E2"].value == 40.0
