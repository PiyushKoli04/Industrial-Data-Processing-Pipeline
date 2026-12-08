from __future__ import annotations

from types import SimpleNamespace

from schemas import DocumentType
from services.classification import classify_pages, classify_text, score_document


def page(text: str, headers: list[str] | None = None) -> SimpleNamespace:
    tables = []
    if headers:
        tables.append(SimpleNamespace(headers=headers))
    return SimpleNamespace(text=text, tables=tables)


def test_invoice_with_table_headers_is_classified():
    result = classify_text(
        "INVOICE 1042\nBluepeak Supplies\nDate 2026-12-04\n"
        "Item Quantity Total\nNotebook 2 40.00\nGrand total 120.00",
        ["Item", "Quantity", "Total"],
    )
    assert result.label == "invoice"
    assert 0.55 <= result.confidence <= 0.99


def test_receipt_is_classified():
    result = classify_text("SCANNED RECEIPT\nBluepeak Supplies\nTotal 99.50\nThank you")
    assert result.label == "receipt"
    assert result.confidence > 0.5


def test_form_is_classified():
    result = classify_text(
        "APPLICATION FORM\nName Navin\nRoll Number 2026-0042\nCourse Data Entry"
    )
    assert result.label == "form"


def test_evaluation_sheet_is_classified():
    result = classify_text(
        "MARKSHEET Semester 4\n"
        "Subject Code Max Marks Marks Obtained\n"
        "ENGLISH 100 68\nHINDI 100 72",
        ["Subject Code", "Max Marks", "Marks Obtained"],
    )
    assert result.label == "evaluation_sheet"


def test_prescription_is_classified():
    result = classify_text(
        "PRESCRIPTION\nRx Paracetamol 500 mg\n"
        "Take twice daily\nDoctor: Example Clinic"
    )
    assert result.label == "prescription"


def test_empty_text_is_unknown():
    result = classify_text("")
    assert result == DocumentType()
    assert result.label == "unknown"
    assert result.confidence == 0.0


def test_attendance_sheet_is_unknown():
    result = classify_text("ROTATED ATTENDANCE SHEET\nWeek 12\nPresent 24\nAbsent 2")
    assert result.label == "unknown"


def test_conflicting_receipt_and_form_is_unknown():
    result = classify_text(
        "SCANNED RECEIPT\nBluepeak Supplies\nTotal 99.50\nThank you\n"
        "APPLICATION FORM\nName Navin\nRoll Number 2026-0042\nCourse Data Entry"
    )
    assert result.label == "unknown"


def test_low_confidence_is_gated_to_unknown():
    result = classify_text(
        "RECEIPT\nThank you",
        confidence_threshold=0.95,
    )
    assert result.label == "unknown"
    assert result.confidence == 0.0


def test_classify_pages_reads_all_pages_and_table_headers():
    pages = [
        page("INVOICE 1042\nBluepeak Supplies"),
        page("Item Quantity Total\nNotebook 2 40.00", ["Item", "Quantity", "Total"]),
    ]
    result = classify_pages(pages)
    assert result.label == "invoice"


def test_scores_are_exposed_for_diagnostics_but_not_persisted():
    scores = score_document("INVOICE 1042 Grand total 120.00")
    assert scores["invoice"] > scores["receipt"]
    assert set(scores) >= {"invoice", "receipt", "unknown"}
