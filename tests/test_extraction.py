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


def column_layout_invoice_words() -> list[Word]:
    """A letterhead, two-column party block, line-item table and summary.

    The coordinates mirror a real 300 DPI PDF page where the invoice heading
    and invoice number share a baseline, FROM/BILL TO are side-by-side
    columns, and the summary amounts sit in a separate right column.
    """
    return [
        word("INVOICE", 51, 58, 96, height=22),
        word("Invoice", 428, 57, 35, height=12),
        word("#:", 465, 57, 9, height=12),
        word("INV-2026-0418", 476, 57, 67, height=12),
        word("Date:", 429, 72, 25, height=10),
        word("December", 456, 72, 46, height=10),
        word("16,", 506, 72, 14, height=10),
        word("2026", 522, 72, 22, height=10),
        word("FROM", 52, 113, 28, height=10),
        word("BILL", 298, 113, 21, height=10),
        word("TO", 322, 113, 13, height=10),
        word("Northstar", 51, 135, 48, height=11),
        word("Design", 102, 135, 29, height=11),
        word("Studio", 134, 135, 34, height=11),
        word("Harborview", 298, 135, 52, height=11),
        word("Retail", 352, 135, 26, height=11),
        word("Group", 381, 135, 26, height=11),
        word("412", 51, 151, 18, height=11),
        word("Mercer", 72, 151, 30, height=11),
        word("Street,", 105, 151, 30, height=11),
        word("Suite", 138, 151, 25, height=11),
        word("3B", 166, 151, 12, height=11),
        word("880", 298, 151, 18, height=11),
        word("Waterfront", 319, 151, 44, height=11),
        word("Avenue", 366, 151, 34, height=11),
        word("billing@northstardesign.example", 51, 167, 150, height=10),
        word("accounts@harborviewretail.example", 298, 167, 152, height=10),
        word("Description", 56, 206, 55, height=10),
        word("Qty", 375, 206, 17, height=10),
        word("Price", 441, 206, 25, height=10),
        word("Total", 517, 206, 23, height=10),
        word("Brand", 56, 236, 25, height=10),
        word("Identity", 84, 236, 35, height=10),
        word("&", 122, 236, 6, height=10),
        word("Style", 134, 236, 20, height=10),
        word("Guide", 158, 236, 28, height=10),
        word("1", 386, 236, 5, height=10),
        word("$1,200.00", 419, 236, 47, height=10),
        word("$1,200.00", 493, 236, 47, height=10),
        word("Website", 56, 268, 29, height=10),
        word("UI", 88, 268, 12, height=10),
        word("Wireframes", 103, 268, 49, height=10),
        word("(5", 155, 268, 10, height=10),
        word("Pages)", 168, 268, 28, height=10),
        word("5", 386, 268, 5, height=10),
        word("$150.00", 428, 268, 39, height=10),
        word("$750.00", 502, 268, 38, height=10),
        word("Print", 56, 299, 17, height=10),
        word("Collateral", 76, 299, 43, height=10),
        word("&", 122, 299, 6, height=10),
        word("Packaging", 134, 299, 46, height=10),
        word("Mockups", 183, 299, 35, height=10),
        word("2", 386, 299, 5, height=10),
        word("$225.00", 428, 299, 39, height=10),
        word("$450.00", 502, 299, 38, height=10),
        word("Summary", 327, 338, 44, height=10),
        word("Subtotal", 327, 361, 38, height=10),
        word("$2,400.00", 493, 361, 47, height=10),
        word("Tax", 327, 388, 15, height=10),
        word("(10%)", 345, 388, 28, height=10),
        word("$240.00", 494, 388, 42, height=10),
        word("Total", 327, 418, 22, height=10),
        word("Due", 351, 418, 18, height=10),
        word("$2,640.00", 487, 418, 47, height=10),
        word("Payment", 51, 464, 32, height=10),
        word("Note:", 86, 464, 24, height=10),
        word("Please", 113, 464, 28, height=10),
        word("make", 144, 464, 20, height=10),
        word("payment", 167, 464, 35, height=10),
        word("within", 205, 464, 28, height=10),
        word("30", 236, 464, 10, height=10),
        word("days.", 249, 464, 20, height=10),
        word("Reference", 272, 464, 40, height=10),
        word("Invoice", 315, 464, 29, height=10),
        word("INV-2026-0418.", 347, 464, 68, height=10),
    ]


def test_column_layout_invoice_extracts_fields_and_line_items():
    words = column_layout_invoice_words()
    tables = detect_tables(None, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == ["Item", "Quantity", "Price", "Total"]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["Brand Identity & Style Guide", "1", "$1,200.00", "$1,200.00"],
        ["Website UI Wireframes (5 Pages)", "5", "$150.00", "$750.00"],
        ["Print Collateral & Packaging Mockups", "2", "$225.00", "$450.00"],
    ]

    extraction = extract_page(None, words, 1)
    fields = {field.key: field for field in extraction.fields}
    assert fields["invoice_no"].value == "INV-2026-0418"
    assert fields["invoice_date"].value == "2026-12-16"
    assert fields["subtotal"].value == 2400.0
    assert fields["tax"].value == 240.0
    assert fields["total"].value == 2640.0
    assert fields["vendor_name"].value == "Northstar Design Studio"
    assert fields["customer_name"].value == "Harborview Retail Group"
    assert fields["email"].value == "billing@northstardesign.example"
    for key in ("subtotal", "tax", "total"):
        assert "unparsed" not in fields[key].flags
    assert "below_label" in fields["customer_name"].flags
    assert "below_label" in fields["vendor_name"].flags


def test_pattern_fallback_trims_sentence_punctuation():
    words = [
        word("Payment", 40, 40, 56),
        word("Reference", 100, 40, 72),
        word("Invoice", 176, 40, 56),
        word("INV-2026-0418.", 236, 40, 96),
    ]
    fields = {field.key: field for field in extract_fields(words, 1)}
    assert fields["invoice_no"].value == "INV-2026-0418"
    assert fields["invoice_no"].raw_value == "INV-2026-0418"


def marksheet_words() -> tuple[list[Word], np.ndarray]:
    """Synthetic 300-DPI-style marksheet with a dark header and pale grid.

    Mirrors the real-world failure: a coloured header row, pale rules, wrapped
    "Mathemati/cs" header, title/form labels that look like field names and a
    page width that triggers downscaling before table detection.
    """
    col_bounds = [120, 220, 820, 1070, 1320, 1570, 1820, 2080]
    header_top, header_bottom = 270, 450
    row_bounds = [450, 600, 750, 900, 1050]
    image = Image.new("RGB", (2200, 1300), "white")
    draw = ImageDraw.Draw(image)
    draw.rectangle((col_bounds[0], header_top, col_bounds[-1], header_bottom), fill=(23, 52, 92))
    rule_colour = (216, 216, 216)
    for x in col_bounds:
        draw.line((x, header_top, x, row_bounds[-1]), fill=rule_colour, width=4)
    for y in [header_top, *row_bounds]:
        draw.line((col_bounds[0], y, col_bounds[-1], y), fill=rule_colour, width=4)

    def centred(
        parts: list[str],
        left: int,
        right: int,
        y: float,
        height: float,
        factor: float = 12.5,
    ) -> list[Word]:
        widths = [max(14.0, len(part) * factor) for part in parts]
        gap = 6.0
        total = sum(widths) + gap * (len(parts) - 1)
        cursor = (left + right - total) / 2.0
        result = []
        for part, width in zip(parts, widths):
            result.append(word(part, cursor, y, width, height=height))
            cursor += width + gap
        return result

    words: list[Word] = []
    words += [
        word("Student", 120, 20, 190, height=70),
        word("Marks", 320, 20, 150, height=70),
        word("&", 480, 20, 36, height=70),
        word("Average", 526, 20, 200, height=70),
        word("Sheet", 736, 20, 140, height=70),
    ]
    words += [
        word("Class", 120, 115, 64, height=42),
        word("/", 190, 115, 12, height=42),
        word("Grade:", 208, 115, 70, height=42),
        word("Term", 1300, 115, 58, height=42),
        word("/", 1364, 115, 12, height=42),
        word("Exam:", 1382, 115, 66, height=42),
    ]
    words += [
        word("Student", 120, 175, 82, height=42),
        word("Name:", 206, 175, 66, height=42),
        word("Aarav", 284, 175, 62, height=42),
        word("Sharma", 352, 175, 78, height=42),
        word("Term:", 1300, 175, 58, height=42),
        word("Spring", 1364, 175, 70, height=42),
    ]

    header_y = 336
    for index, parts in enumerate(
        [["#"], ["Student", "Name"], [], ["Science"], ["English"], ["Total"], ["Average"]]
    ):
        words += centred(parts, col_bounds[index], col_bounds[index + 1], header_y, 48)
    words += centred(["Mathemati"], col_bounds[2], col_bounds[3], 316, 45)
    words += centred(["cs"], col_bounds[2], col_bounds[3], 368, 43)

    rows = [
        (0, [["1"], ["Aarav", "Sharma"], ["88"], ["92"], ["85"], ["265"], ["88.33"]]),
        (1, [["2"], ["Priya", "Patel"], ["95"], ["89"], ["91"], ["275"], ["91.67"]]),
        (2, [["3"], ["Rohan", "Mehta"], ["76"], ["81"], ["78"], ["235"], ["78.33"]]),
        (3, [[], ["Class", "Average"], ["83.50"], ["84.00"], ["84.50"], ["252.00"], ["84.00"]]),
    ]
    for row_index, cell_parts in rows:
        y = row_bounds[row_index] + 54
        for column_index, parts in enumerate(cell_parts):
            if parts:
                words += centred(
                    parts,
                    col_bounds[column_index],
                    col_bounds[column_index + 1],
                    y,
                    42,
                )

    words += [
        word("Average", 120, 1085, 86, height=42),
        word("Calculation", 214, 1085, 112, height=42),
        word("Reference", 334, 1085, 100, height=42),
        word("Student", 120, 1140, 70, height=42),
        word("Average:", 198, 1140, 78, height=42),
        word("Add", 284, 1140, 40, height=42),
        word("marks", 332, 1140, 62, height=42),
        word("and", 402, 1140, 44, height=42),
        word("divide", 454, 1140, 60, height=42),
        word("by", 522, 1140, 28, height=42),
        word("10.", 558, 1140, 32, height=42),
        word("Student", 120, 1210, 60, height=35),
        word("Marks", 190, 1210, 58, height=35),
        word("&", 256, 1210, 18, height=35),
        word("Average", 282, 1210, 78, height=35),
        word("Sheet", 368, 1210, 54, height=35),
        word("Page", 1840, 1210, 44, height=35),
        word("1", 1892, 1210, 10, height=35),
        word("of", 1910, 1210, 20, height=35),
        word("1", 1938, 1210, 10, height=35),
    ]
    return words, np.array(image)


def test_ruled_marksheet_with_dark_header_and_pale_grid_extracts_all_rows():
    words, image = marksheet_words()
    tables = detect_tables(image, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == [
        "#",
        "Student Name",
        "Mathematics",
        "Science",
        "English",
        "Total",
        "Average",
    ]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["1", "Aarav Sharma", "88", "92", "85", "265", "88.33"],
        ["2", "Priya Patel", "95", "89", "91", "275", "91.67"],
        ["3", "Rohan Mehta", "76", "81", "78", "235", "78.33"],
        ["", "Class Average", "83.50", "84.00", "84.50", "252.00", "84.00"],
    ]

    extraction = extract_page(image, words, 1)
    fields = {field.key: field for field in extraction.fields}
    assert fields["student_name"].value == "Aarav Sharma"
    assert fields["semester"].value == "Spring"
    assert len(extraction.tables) == 1


def test_fallback_marksheet_skips_prose_after_table_and_reads_header_fragments():
    words, _ = marksheet_words()
    tables = detect_tables(None, words, 1)
    assert len(tables) == 1
    table = tables[0]
    assert table.headers == [
        "#",
        "Student Name",
        "Mathematics",
        "Science",
        "English",
        "Total",
        "Average",
    ]
    assert [[cell.text for cell in row.cells] for row in table.rows] == [
        ["1", "Aarav Sharma", "88", "92", "85", "265", "88.33"],
        ["2", "Priya Patel", "95", "89", "91", "275", "91.67"],
        ["3", "Rohan Mehta", "76", "81", "78", "235", "78.33"],
        ["", "Class Average", "83.50", "84.00", "84.50", "252.00", "84.00"],
    ]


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
