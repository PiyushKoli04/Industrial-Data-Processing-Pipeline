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


def test_fallback_table_detects_split_header_and_sparse_rows():
    words = [
        word("Students", 9, 286, 155, height=40),
        word("morhs", 241, 286, 100, height=40),
        word("7ota", 473, 286, 81, height=40),
        word("Fees", 680, 286, 76, height=40),
        word("Obtained", 254, 335, 127, height=40),
        word("mous", 502, 335, 82, height=40),
        word("Rudva", 54, 412, 100, height=40),
        word("300", 286, 412, 67, height=40),
        word("600", 514, 412, 61, height=40),
        word("10,000", 692, 412, 96, height=40),
        word("Pigush", 60, 493, 108, height=40),
        word("400", 290, 493, 62, height=40),
        word("600", 514, 493, 57, height=40),
        word("10,000", 688, 493, 94, height=40),
        word("Sarthak", 76, 575, 111, height=40),
        word("600", 515, 575, 59, height=40),
        word("Sur59", 82, 649, 92, height=40),
        word("600", 304, 649, 60, height=40),
        word("10,000", 684, 649, 104, height=40),
        word("Sanil", 77, 733, 68, height=40),
        word("350", 311, 733, 70, height=40),
        word("600", 527, 733, 57, height=40),
    ]
    tables = detect_tables(None, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == [
        "Student",
        "Marks Obtained",
        "Total Marks",
        "Fees",
    ]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Rudva", "300", "600", "10,000"],
        ["Pigush", "400", "600", "10,000"],
        ["Sarthak", "", "600", ""],
        ["Sur59", "600", "", "10,000"],
        ["Sanil", "350", "600", ""],
    ]


def test_fallback_table_splits_merged_numeric_cells():
    words = [
        word("Fees", 1231, 41, 181, height=86),
        word("of", 1066, 46, 66, height=105),
        word("out", 933, 55, 91, height=107),
        word("Marks", 517, 74, 173, height=76),
        word("Students", 125, 76, 225, height=79),
        word("mashs", 935, 136, 184, height=92),
        word("Obtained", 563, 152, 214, height=71),
        word("50010,000", 953, 265, 482, height=116),
        word("Ram", 212, 295, 159, height=86),
        word("300", 623, 295, 133, height=76),
        word("10,000", 1240, 422, 184, height=107),
        word("500", 968, 425, 123, height=106),
        word("375", 626, 435, 133, height=86),
        word("Sita", 239, 448, 155, height=76),
        word("500", 939, 731, 146, height=91),
        word("Rudra", 210, 751, 213, height=86),
        word("10,000", 1216, 886, 249, height=106),
        word("500", 976, 887, 140, height=81),
        word("500", 631, 893, 133, height=76),
        word("om", 239, 901, 141, height=76),
    ]
    tables = detect_tables(None, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == [
        "Student",
        "Marks Obtained",
        "Total Marks",
        "Fees",
    ]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Ram", "300", "500", "10,000"],
        ["Sita", "375", "500", "10,000"],
        ["Rudra", "", "500", ""],
        ["om", "500", "500", "10,000"],
    ]


def test_fallback_table_ignores_invoice_title_lines():
    words = [
        word("INVOICE", 40, 40, 120),
        word("1042", 180, 40, 60),
        word("Bluepeak", 40, 100, 100),
        word("Supplies", 150, 100, 90),
        word("Date", 40, 150, 50),
        word("2026-12-04", 100, 150, 120),
        word("Item", 40, 220, 45),
        word("Quantity", 180, 220, 80),
        word("Total", 340, 220, 50),
        word("Notebook", 40, 260, 90),
        word("2", 180, 260, 12),
        word("40.00", 340, 260, 50),
        word("Shipping", 40, 300, 80),
        word("1", 180, 300, 12),
        word("10.00", 340, 300, 50),
        word("Grand", 40, 360, 55),
        word("total", 100, 360, 40),
        word("120.00", 150, 360, 60),
    ]
    tables = detect_tables(None, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == ["Item", "Quantity", "Total"]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Notebook", "2", "40.00"],
        ["Shipping", "1", "10.00"],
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
