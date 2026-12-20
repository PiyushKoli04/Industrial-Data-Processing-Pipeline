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


def test_evaluation_sheet_marks_table_is_classified():
    result = classify_text(
        "Page No.: Date\n"
        "Student marks Age Fees\n"
        "Rudra 300/500 20 10,000\n"
        "Karthik 470/500 22 20,000",
        ["Student", "marks", "Age", "Fees"],
    )
    assert result.label == "evaluation_sheet"
    assert result.confidence >= 0.55


def test_evaluation_sheet_marks_table_with_garbled_marks_header_is_classified():
    result = classify_text(
        "Page No Date\n"
        "Student maks Ase .Fees\n"
        "Rudra 300/500 20 10,000\n"
        "Karthik 470/500 22 20,000",
        ["Student", "maks", "Ase", ".Fees"],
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


def test_invoice_title_survives_noisy_ocr():
    result = classify_text(
        "2 BUSINESS    INVOICE\n"
        "eer Sepues inare\n"
        "Thamd Hou ar Vaur Buslmane\n"
        "Phanke for pouur Sutmand decatdae"
    )
    assert result.label == "invoice"
    assert result.confidence >= 0.55


def test_financial_report_with_currency_and_percentage_columns_is_classified():
    result = classify_text(
        "Choose This Year YTD\n"
        "Category Invoices Charges AMT Paid Due Collections Average Invoice\n"
        "Belleair Beach 2 1.1% $6985.00 $2,200.00 $4,785.00 43.5% $3,492.50\n"
        "Boca Raton 4 0.6% $245.00 $2,158.00 $187.00 92.0% $2,345.00\n"
        "Boynton Beach 25 14.4% $53,658.24 $13,396.38 $40,271.51 63.2% $2,146.33\n"
        "Dover 3 1.7% $7,594.00 $2,354.95 $5,239.05 35.7% $2,531.33\n"
        "Fort Lauderdale 5 2.9% $18,073.00 $4,529.95 $13,543.05 28.6% $3,614.60"
    )
    assert result.label == "financial_statement"
    assert result.confidence >= 0.55


def test_sales_order_table_is_classified_as_data_table():
    result = classify_text(
        "A\n"
        "1 (ountry - Salesperson - Order Date - Orderit) - Units Order Amount\n"
        "USA Fuller 1/01/2021 10392 13 1,440.00\n"
        "UK Gloucester 2/01/2021 10391 17 716.72\n"
        "UK Bromley 2/01/2021 10771 18 344.00"
    )
    assert result.label == "data_table"
    assert result.confidence >= 0.55


def test_invoice_heading_wins_over_order_table_columns():
    result = classify_text(
        "INVOICE 1042\n"
        "Order Date 2026-12-04 Salesperson Navin Units 2 Order Amount 120.00",
        ["Item", "Quantity", "Total"],
    )
    assert result.label == "invoice"
