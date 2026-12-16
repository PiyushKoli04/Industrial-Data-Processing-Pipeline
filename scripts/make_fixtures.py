"""Generate the twenty synthetic Phase 1/6 benchmark documents.

The files contain no personal data. They are intentionally simple so that the
pipeline can be exercised end to end without shipping scanned paper. The set
covers clean print, rotation, blur, low contrast, low light, noise, handwriting,
ruled tables, embedded text, mixed pages and template reuse.
"""

from __future__ import annotations

import random
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore[no-redef]

ROOT = Path(__file__).resolve().parents[1]
FIXTURE_DIR = ROOT / "fixtures"

FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\arial.ttf"),
    Path(r"C:\Windows\Fonts\segoeui.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
]
HANDWRITING_FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\comic.ttf"),
    Path(r"C:\Windows\Fonts\segoeuii.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Oblique.ttf"),
]


def _font(size: int, handwriting: bool = False) -> ImageFont.FreeTypeFont:
    candidates = HANDWRITING_FONT_CANDIDATES if handwriting else FONT_CANDIDATES
    for path in candidates:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    for path in FONT_CANDIDATES:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover
        return ImageFont.load_default()


def draw_page(
    path: Path,
    lines: list[str],
    size: tuple[int, int] = (1400, 900),
    rotate: float = 0.0,
    ink: str = "#111111",
    paper: str = "white",
    handwriting: bool = False,
    blur: float = 0.0,
    noise: int = 0,
) -> Path:
    image = Image.new("RGB", size, paper)
    draw = ImageDraw.Draw(image)
    font = _font(52, handwriting=handwriting)
    title_font = _font(64, handwriting=handwriting)
    y = 70
    for index, line in enumerate(lines):
        draw.text(
            (80, y),
            line,
            fill=ink,
            font=title_font if index == 0 else font,
        )
        y += 95
    if rotate:
        image = image.rotate(rotate, expand=False, fillcolor=paper)
    if blur:
        image = image.filter(ImageFilter.GaussianBlur(blur))
    if noise:
        rng = random.Random(2026)
        pixels = image.load()
        width, height = image.size
        for _ in range(noise):
            x = rng.randrange(width)
            y_pos = rng.randrange(height)
            shade = rng.randrange(0, 150)
            pixels[x, y_pos] = (shade, shade, shade)
    image.save(path)
    return path


def text_pdf(path: Path, pages: int = 1, label: str = "INVOICE") -> Path:
    document = fitz.open()
    for index in range(pages):
        page = document.new_page(width=595, height=842)
        page.insert_text((60, 75), f"{label} {1042 + index}", fontsize=26)
        page.insert_text((60, 115), "Bluepeak Supplies", fontsize=18)
        page.insert_text((60, 150), "Date 2026-12-04", fontsize=16)
        page.insert_text((60, 195), "Item          Quantity      Total", fontsize=15)
        page.insert_text((60, 225), "Notebook            2         40.00", fontsize=15)
        page.insert_text((60, 255), "Shipping            1         10.00", fontsize=15)
        page.insert_text((60, 305), "Grand total 120.00", fontsize=18)
    document.save(path)
    document.close()
    return path


def scanned_pdf(path: Path, image_path: Path) -> Path:
    document = fitz.open()
    page = document.new_page(width=595, height=421)
    page.insert_image(page.rect, filename=str(image_path))
    document.save(path)
    document.close()
    return path


def mixed_pdf(path: Path, image_path: Path) -> Path:
    document = fitz.open()
    first = document.new_page(width=595, height=842)
    first.insert_text((60, 75), "MIXED DOCUMENT", fontsize=26)
    first.insert_text((60, 120), "This page has an embedded text layer.", fontsize=16)
    first.insert_text((60, 155), "Grand total 120.00", fontsize=16)
    second = document.new_page(width=595, height=421)
    second.insert_image(second.rect, filename=str(image_path))
    document.save(path)
    document.close()
    return path


def form_pdf(path: Path, pages: int = 3) -> Path:
    document = fitz.open()
    for index in range(pages):
        page = document.new_page(width=595, height=842)
        page.insert_text((60, 75), f"APPLICATION FORM {index + 1}", fontsize=26)
        page.insert_text((60, 115), "Name Navin", fontsize=18)
        page.insert_text(
            (60, 150), f"Roll Number 2026-{1000 + index}", fontsize=16
        )
        page.insert_text((60, 185), "Course Data Entry", fontsize=16)
        page.insert_text((60, 230), "I confirm the details above.", fontsize=14)
    document.save(path)
    document.close()
    return path


def dense_table(path: Path) -> Path:
    image = Image.new("RGB", (1400, 900), "white")
    draw = ImageDraw.Draw(image)
    title_font = _font(58)
    font = _font(38)
    draw.text((70, 55), "EVALUATION SHEET", fill="#111111", font=title_font)
    headers = ["Student", "Roll No", "Score", "Grade"]
    columns = [70, 470, 800, 1080, 1330]
    top = 170
    row_height = 95
    for row in range(6):
        y = top + row * row_height
        draw.line((columns[0], y, columns[-1], y), fill="#333333", width=3)
    for x in columns:
        draw.line((x, top, x, top + 5 * row_height), fill="#333333", width=3)
    for index, header in enumerate(headers):
        draw.text(
            (columns[index] + 12, top + 24),
            header,
            fill="#111111",
            font=font,
        )
    rows = [
        ["Aarav", "2026-0042", "88", "A"],
        ["Meera", "2026-0043", "91", "A"],
        ["Rohan", "2026-0044", "76", "B"],
        ["Isha", "2026-0045", "84", "B"],
        ["Kabir", "2026-0046", "95", "A"],
    ]
    for row_index, values in enumerate(rows, start=1):
        for column_index, value in enumerate(values):
            draw.text(
                (columns[column_index] + 12, top + row_index * row_height + 24),
                value,
                fill="#111111",
                font=font,
            )
    image.save(path)
    return path


def build_fixtures(directory: Path | None = None) -> list[dict[str, str]]:
    directory = Path(directory or FIXTURE_DIR)
    directory.mkdir(parents=True, exist_ok=True)

    receipt = draw_page(
        directory / "receipt_source.png",
        ["SCANNED RECEIPT", "Bluepeak Supplies", "Total 99.50", "Thank you"],
    )
    form = draw_page(
        directory / "form_source.png",
        ["APPLICATION FORM", "Name Navin", "Roll Number 2026-0042", "Course Data Entry"],
    )
    rotated = draw_page(
        directory / "rotated_scan.png",
        ["ROTATED ATTENDANCE SHEET", "Week 12", "Present 24", "Absent 2"],
        rotate=3.5,
    )
    low_contrast = draw_page(
        directory / "low_contrast.png",
        ["LOW CONTRAST INVOICE", "Invoice 7781", "Total 270.00"],
        ink="#777777",
        paper="#efefef",
    )
    blurred = draw_page(
        directory / "blurred_receipt.png",
        ["SCANNED RECEIPT", "Bluepeak Supplies", "Total 88.25", "Thank you"],
        blur=1.1,
    )
    low_light = draw_page(
        directory / "low_light_form.png",
        ["APPLICATION FORM", "Name Navin", "Roll Number 2026-0043", "Course Data Entry"],
        ink="#e8e8e8",
        paper="#2b2b2b",
    )
    handwritten = draw_page(
        directory / "handwritten_note.png",
        ["HANDWRITTEN NOTE", "Name Navin", "Total 75.00", "Paid"],
        handwriting=True,
    )
    rotated_invoice = draw_page(
        directory / "rotated_invoice.png",
        ["INVOICE 9001", "Date 2026-12-05", "Total 310.00"],
        rotate=2.0,
    )
    faint = draw_page(
        directory / "faint_scan.png",
        ["FAINT INVOICE", "Invoice 8110", "Total 64.00"],
        ink="#9a9a9a",
    )
    noisy = draw_page(
        directory / "noisy_receipt.png",
        ["NOISY RECEIPT", "Bluepeak Supplies", "Total 52.75"],
        noise=700,
    )
    template_a = draw_page(
        directory / "template_invoice_a.png",
        ["INVOICE TEMPLATE", "Invoice 3001", "Date 2026-12-06", "Total 150.00"],
    )
    template_b = draw_page(
        directory / "template_invoice_b.png",
        ["INVOICE TEMPLATE", "Invoice 3002", "Date 2026-12-07", "Total 175.00"],
    )

    fixtures: list[dict[str, str]] = []

    def add(name: str, path: Path, note: str) -> None:
        fixtures.append({"name": name, "path": str(path), "note": note})

    add("digital_invoice.pdf", text_pdf(directory / "digital_invoice.pdf"), "embedded text")
    add(
        "digital_invoice_multipage.pdf",
        text_pdf(directory / "digital_invoice_multipage.pdf", pages=2),
        "2 embedded pages",
    )
    add(
        "scanned_receipt.pdf",
        scanned_pdf(directory / "scanned_receipt.pdf", receipt),
        "scanned PDF",
    )
    add(
        "scanned_form.pdf",
        scanned_pdf(directory / "scanned_form.pdf", form),
        "scanned PDF",
    )
    add("receipt.jpg", draw_page(directory / "receipt.jpg", ["RECEIPT JPG", "Total 45.00", "Cash"]), "JPG")
    add(
        "application_form.png",
        draw_page(directory / "application_form.png", ["APPLICATION PNG", "Name Navin", "Roll 2026-0042"]),
        "PNG",
    )
    add(
        "attendance.tiff",
        directory / "attendance.tiff",
        "2-frame TIFF",
    )
    add("rotated_scan.png", rotated, "deskew fixture")
    add("low_contrast.png", low_contrast, "threshold fixture")
    add(
        "mixed_document.pdf",
        mixed_pdf(directory / "mixed_document.pdf", receipt),
        "embedded + scanned pages",
    )
    add("blurred_receipt.png", blurred, "blurred scan")
    add("low_light_form.png", low_light, "low-light form")
    add("handwritten_note.png", handwritten, "handwriting-style note")
    add(
        "multi_page_form.pdf",
        form_pdf(directory / "multi_page_form.pdf"),
        "3 embedded pages",
    )
    add("rotated_invoice.png", rotated_invoice, "rotation fixture")
    add(
        "dense_table.png",
        dense_table(directory / "dense_table.png"),
        "ruled evaluation table",
    )
    add("faint_scan.png", faint, "faint print")
    add("noisy_receipt.png", noisy, "noise fixture")
    add("template_invoice_a.png", template_a, "template reuse A")
    add("template_invoice_b.png", template_b, "template reuse B")

    first = Image.open(receipt)
    second = Image.open(form)
    first.save(
        directory / "attendance.tiff",
        save_all=True,
        append_images=[second],
    )
    first.close()
    second.close()

    return fixtures


def main() -> None:
    fixtures = build_fixtures()
    print(f"Wrote {len(fixtures)} fixtures to {FIXTURE_DIR}")
    for item in fixtures:
        print(f"  {item['name']:<32} {item['note']}")


if __name__ == "__main__":
    main()
