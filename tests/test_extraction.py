from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

from schemas import Word
from services.extraction import extract_page
from services.fields import extract_fields
from services.layout import group_lines, words_outside_regions
from services.schema_builder import suggest_schema
from services.tables import detect_tables


def word(
    text: str,
    x0: float,
    y0: float,
    width: float | None = None,
    height: float = 18,
    confidence: float = 0.96,
) -> Word:
    x1 = x0 + (width if width is not None else max(18, len(text) * 8))
    return Word(text=text, bbox=(x0, y0, x1, y0 + height), confidence=confidence)


def invoice_words() -> list[Word]:
    return [
        word("Invoice", 40, 40, 58),
        word("No", 104, 40, 20),
        word("INV-0042", 130, 40, 88),
        word("Date", 40, 80, 34),
        word("12/04/2026", 84, 80, 90),
        word("Grand", 40, 120, 46),
        word("total", 92, 120, 34),
        word("1,240.50", 134, 120, 72),
        word("Customer", 40, 160, 74),
        word("Acme", 40, 200, 40),
        word("Traders", 86, 200, 58),
    ]


def test_group_lines_orders_words_left_to_right():
    words = [
        word("Total", 150, 40),
        word("Invoice", 40, 42),
        word("120.00", 250, 41),
        word("Date", 40, 90),
    ]
    lines = group_lines(words)
    assert len(lines) == 2
    assert [w.text for w in lines[0].words] == ["Invoice", "Total", "120.00"]
    assert [w.text for w in lines[1].words] == ["Date"]


def test_words_outside_regions_uses_centres():
    inside = word("Total", 40, 40)
    outside = word("Invoice", 400, 400)
    remaining = words_outside_regions([inside, outside], [(0, 0, 200, 200)])
    assert remaining == [outside]


def test_extract_fields_from_labels_and_below_label_value():
    fields = {field.key: field for field in extract_fields(invoice_words(), 1)}
    assert set(fields) == {"invoice_no", "invoice_date", "total", "customer_name"}
    assert fields["invoice_no"].value == "INV-0042"
    assert fields["invoice_no"].data_type == "text"
    assert fields["invoice_date"].value == "2026-04-12"
    assert fields["total"].value == 1240.5
    assert fields["customer_name"].value == "Acme Traders"
    assert "below_label" in fields["customer_name"].flags


def test_extract_fields_marks_low_confidence():
    words = invoice_words()
    words[2] = words[2].model_copy(update={"confidence": 0.4})
    fields = {field.key: field for field in extract_fields(words, 1)}
    assert fields["invoice_no"].confidence == 0.4
    assert "low_confidence" in fields["invoice_no"].flags


def test_extract_fields_ignores_excluded_table_regions():
    words = invoice_words()
    fields = {field.key: field for field in extract_fields(
        words,
        1,
        exclude_bboxes=[(0, 0, 300, 70)],
    )}
    assert "invoice_no" not in fields
    assert "invoice_date" in fields


def test_pattern_fallback_finds_invoice_email_and_total():
    words = [
        word("Document", 40, 40, 66),
        word("INV-2026-77", 112, 40, 96),
        word("Billing", 40, 80, 48),
        word("billing@example.com", 94, 80, 150),
        word("Grand", 40, 120, 46),
        word("total", 92, 120, 34),
        word("1,240.50", 134, 120, 72),
    ]
    fields = {field.key: field for field in extract_fields(words, 1)}
    assert fields["invoice_no"].value == "INV-2026-77"
    assert fields["email"].value == "billing@example.com"
    assert fields["total"].value == 1240.5


def test_fallback_table_detection_skips_summary_lines():
    words = [
        word("Item", 40, 200, 34),
        word("Quantity", 180, 200, 62),
        word("Amount", 340, 200, 52),
        word("Notebook", 40, 230, 66),
        word("2", 180, 230, 10),
        word("40.00", 340, 230, 40),
        word("Shipping", 40, 260, 62),
        word("1", 180, 260, 10),
        word("10.00", 340, 260, 40),
        word("Grand", 40, 300, 44),
        word("total", 90, 300, 32),
        word("1,240.50", 128, 300, 66),
    ]
    tables = detect_tables(None, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == ["Item", "Quantity", "Amount"]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Notebook", "2", "40.00"],
        ["Shipping", "1", "10.00"],
    ]


def test_inventory_title_does_not_match_invoice_pattern():
    words = [
        word("Inventory", 214, 324, 146),
        word("&", 370, 324, 20),
        word("Expense", 400, 324, 120),
        word("Ledger", 530, 324, 100),
    ]
    fields = {field.key: field for field in extract_fields(words, 1)}
    assert "invoice_no" not in fields


def test_ledger_header_row_is_not_read_as_fields():
    words = [
        word("Date", 195, 548, 74, height=40),
        word("Item #", 306, 548, 100, height=40),
        word("Description", 452, 548, 167, height=40),
        word("Vendor", 695, 548, 121, height=40),
        word("Category", 844, 548, 145, height=40),
        word("Qty", 1016, 548, 57, height=40),
        word("Unit", 1105, 548, 60, height=40),
        word("($)", 1170, 548, 34, height=40),
        word("Subtotal", 1237, 548, 128, height=40),
        word("Tax", 1387, 548, 56, height=40),
        word("Paid?", 1508, 548, 60, height=40),
        word("(Y/N)", 1575, 548, 55, height=40),
    ]
    fields = {field.key: field for field in extract_fields(words, 1)}
    assert "invoice_no" not in fields
    assert "invoice_date" not in fields
    assert "total" not in fields


def test_unparsed_date_and_amount_values_are_dropped():
    words = [
        word("Date", 40, 40, 40),
        word("Item", 90, 40, 40),
        word("Description", 140, 40, 100),
        word("Total", 40, 80, 50),
        word("Subtotal", 100, 80, 70),
    ]
    fields = {field.key: field for field in extract_fields(words, 1)}
    assert "invoice_date" not in fields
    assert "total" not in fields


LEDGER_HEADERS = [
    "Date",
    "Item #",
    "Description",
    "Vendor",
    "Category",
    "Qty",
    "Unit ($)",
    "Subtotal",
    "Tax",
    "Paid? (Y/N)",
]
LEDGER_ROWS = [
    ("9/12", "E-204", "Galvanized bolts 3/8 x 4", "Home Depot", "Hardware", "120", "0.85", "102.00", "8.16", "Y"),
    ("9/12", "T-011", "Ratchet strap set (4pc)", "Grainger", "Tools", "3", "24.50", "73.50", "5.88", "Y"),
    ("9/13", "S-102", "Safety vests (Class 2 orange)", "Uline", "PPE", "15", "11.20", "168.00", "13.44", "Y"),
    ("9/13", "S-105", "Hard hats yellow", "Uline", "PPE", "8", "16.50", "132.00", "10.56", "Y"),
    ("9/14", "M-08", "Plywood sheets 3/4 CDX", "Lumber Co.", "Materials", "24", "45.00", "1,080.00", "86.40", "Y"),
    ("9/15", "L-01", "Subcontractor labor prep", "JR Masonry", "Labor", "2", "380.00", "760.00", "0.00", "N"),
    ("9/15", "M-14", "Concrete mix 80lb bags", "Lumber Co.", "Materials", "50", "6.25", "312.50", "25.00", "Y"),
    ("9/16", "F-02", "Fuel for gen (15 gal diesel)", "Shell #44", "Fuel", "1", "68.40", "68.40", "5.47", "Y"),
    ("9/16", "E-401", "Extension cords 50ft outdoor", "Home Depot", "Electrical", "6", "29.99", "179.94", "14.39", "Y"),
    ("9/17", "M-32", "Rebar #4 (20ft sticks)", "Steel Direct", "Materials", "18", "14.80", "266.40", "21.31", "Y"),
    ("9/17", "C-01", "Drill bit set (cobalt 29pc)", "Grainger", "Tools", "1", "89.00", "89.00", "7.12", "N"),
    ("9/18", "T-09", "Dumpster rental 10yd 1 wk", "Waste Mgmt", "Rental", "1", "420.00", "420.00", "33.60", "Y"),
    ("9/19", "M-44", "PVC piping 2in schedule 40", "Plumb Depot", "Materials", "12", "11.50", "138.00", "11.04", "Y"),
    ("9/19", "M-46", "PVC couplers elbow fittings", "Plumb Depot", "Materials", "25", "2.10", "52.50", "4.20", "Y"),
    ("9/19", "T-02", "Wrong order / cancelled", "", "", "", "", "", "", ""),
]


def ledger_words() -> list[Word]:
    words = [
        word("Date", 195, 548, 74, height=40),
        word("Item #", 306, 548, 100, height=40),
        word("Description", 452, 548, 167, height=40),
        word("Vendor", 695, 548, 121, height=40),
        word("Category", 844, 548, 145, height=40),
        word("Qty", 1016, 548, 57, height=40),
        word("Unit", 1105, 548, 60, height=40),
        word("($)", 1170, 548, 34, height=40),
        word("Subtotal", 1237, 548, 128, height=40),
        word("Tax", 1387, 548, 56, height=40),
        word("Paid?", 1508, 548, 60, height=40),
        word("(Y/N)", 1575, 548, 55, height=40),
    ]
    columns = [
        (195, 74),
        (306, 100),
        (426, 220),
        (690, 120),
        (844, 140),
        (1016, 50),
        (1105, 100),
        (1237, 120),
        (1387, 90),
        (1508, 80),
    ]
    for index, row in enumerate(LEDGER_ROWS):
        y = 630 + index * 82
        for column, (value, (x, width)) in enumerate(zip(row, columns)):
            if not value:
                continue
            if index == 0 and column == 2:
                words.extend(
                    [
                        word("Galvanized", 426, y, 100, height=30),
                        word("bolts", 534, y, 54, height=30),
                        word("3/8", 426, y + 28, 34, height=30),
                        word("x", 468, y + 28, 12, height=30),
                        word("4", 488, y + 28, 12, height=30),
                    ]
                )
                continue
            words.append(word(value, x, y, width, height=30))
    words.append(word("GRAND", 690, 1845, 70, height=40))
    words.append(word("TOTAL:", 770, 1845, 90, height=40))
    return words


def test_header_anchored_ledger_reads_all_columns_and_rows():
    tables = detect_tables(None, ledger_words(), 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == LEDGER_HEADERS
    cells = [[cell.text for cell in row.cells] for row in table.rows]
    assert len(cells) == 15
    assert cells[0][:3] == ["9/12", "E-204", "Galvanized bolts 3/8 x 4"]
    assert cells[1][:2] == ["9/12", "T-011"]
    assert cells[11][0] == "9/18"
    assert cells[14][:3] == ["9/19", "T-02", "Wrong order / cancelled"]
    assert all("GRAND" not in cell for row in cells for cell in row)


def test_fallback_table_finds_header_above_subject_rows():
    words = [
        # A two-line, multi-word mark-sheet header, skipped by the run scanner.
        word("Subject", 40, 180, 54, height=30),
        word("Code", 100, 180, 36, height=30),
        word("No.", 142, 180, 24, height=30),
        word("and", 170, 180, 24, height=30),
        word("Subject", 200, 180, 54, height=30),
        word("Name", 260, 180, 38, height=30),
        word("Medium", 340, 180, 58, height=30),
        word("Max.", 430, 180, 34, height=30),
        word("Marks", 470, 180, 48, height=30),
        word("In", 540, 180, 16, height=30),
        word("Figures", 562, 180, 52, height=30),
        word("In", 640, 180, 16, height=30),
        word("Words", 662, 180, 44, height=30),
        word("01", 40, 230, 18, height=30),
        word("ENGLISH", 68, 230, 58, height=30),
        word("ENG", 340, 230, 34, height=30),
        word("100", 430, 230, 28, height=30),
        word("068", 510, 230, 70, height=30),
        word("SIXTYEIGHT", 620, 230, 76, height=30),
        word("04", 40, 270, 18, height=30),
        word("HINDI", 68, 270, 40, height=30),
        word("HIN", 340, 270, 30, height=30),
        word("100", 430, 270, 28, height=30),
        word("087", 510, 270, 70, height=30),
        word("EIGHTYSEVEN", 620, 270, 88, height=30),
        word("40", 40, 310, 18, height=30),
        word("MATHEMATICS", 68, 310, 90, height=30),
        word("&STATISTICS", 164, 310, 84, height=30),
        word("ENG", 340, 310, 34, height=30),
        word("100", 430, 310, 28, height=30),
        word("082", 510, 310, 70, height=30),
        word("EIGHTYTWO", 620, 310, 76, height=30),
    ]
    tables = detect_tables(None, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == [
        "Subject Code",
        "Subject",
        "Medium",
        "Max Marks",
        "Marks Obtained",
        "Marks in Words",
    ]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["01", "ENGLISH", "ENG", "100", "068", "SIXTYEIGHT"],
        ["04", "HINDI", "HIN", "100", "087", "EIGHTYSEVEN"],
        ["40", "MATHEMATICS &STATISTICS", "ENG", "100", "082", "EIGHTYTWO"],
    ]


def test_ruled_table_detection_reads_cells():
    image = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(image)
    for x in (40, 200, 360, 520):
        draw.line((x, 200, x, 320), fill="black", width=2)
    for y in (200, 240, 280, 320):
        draw.line((40, y, 520, y), fill="black", width=2)

    words = [
        word("Item", 50, 208, 44),
        word("Quantity", 210, 208, 64),
        word("Amount", 370, 208, 54),
        word("Notebook", 50, 248, 72),
        word("2", 210, 248, 10),
        word("40.00", 370, 248, 40),
        word("Shipping", 50, 288, 62),
        word("1", 210, 288, 10),
        word("10.00", 370, 288, 40),
    ]
    tables = detect_tables(np.array(image), words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == ["Item", "Quantity", "Amount"]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Notebook", "2", "40.00"],
        ["Shipping", "1", "10.00"],
    ]


def test_extract_page_excludes_table_text_from_fields():
    image = Image.new("RGB", (800, 600), "white")
    draw = ImageDraw.Draw(image)
    for x in (40, 250, 460):
        draw.line((x, 200, x, 320), fill="black", width=2)
    for y in (200, 240, 280, 320):
        draw.line((40, y, 460, y), fill="black", width=2)
    words = [
        word("Invoice", 40, 40, 58),
        word("No", 104, 40, 20),
        word("INV-0042", 130, 40, 88),
        word("Item", 50, 208, 40),
        word("Quantity", 260, 208, 64),
        word("Notebook", 50, 248, 72),
        word("2", 260, 248, 10),
        word("Shipping", 50, 288, 62),
        word("1", 260, 288, 10),
    ]
    extraction = extract_page(np.array(image), words, 1)
    assert [table.headers for table in extraction.tables] == [["Item", "Quantity"]]
    assert {field.key for field in extraction.fields} == {"invoice_no"}


def test_schema_builder_keeps_identifiers_text_and_infers_types():
    from tests.phase2_fixtures import make_result

    result = make_result(with_schema=False)
    schema = suggest_schema(result)
    assert schema is not None
    columns = {
        column.key: column
        for sheet in schema.sheets
        for column in sheet.columns
    }
    assert columns["invoice_no"].type == "text"
    assert columns["invoice_date"].type == "date"
    assert columns["total"].type == "decimal"
    assert columns["item"].type == "text"
    assert columns["quantity"].type == "integer"
    assert columns["amount"].type == "decimal"
    assert schema.sheets[-1].record_mode == "page"
