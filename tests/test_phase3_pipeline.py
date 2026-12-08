from __future__ import annotations

from schemas import DocumentResult, PageResult, Word
from services.classification import classify_pages
from services.extraction import extract_page
from services.ingestion import ingest_document, validate_document_file
from tests.helpers import make_text_pdf


def test_classification_is_attached_to_the_contract_for_an_embedded_invoice(tmp_path):
    pdf = make_text_pdf(tmp_path / "invoice.pdf")
    validate_document_file(pdf, "pdf", 10 * 1024 * 1024, max_pages=10)
    pages = ingest_document(pdf, "pdf", engine=None, dpi=200, max_pages=10)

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
        job_id="c" * 32,
        file_name=pdf.name,
        document_type=classify_pages(page_results),
        pages=page_results,
    )
    assert result.document_type.label == "invoice"
    assert 0.0 < result.document_type.confidence <= 1.0
    assert result.model_dump(mode="json")["document_type"]["label"] == "invoice"
