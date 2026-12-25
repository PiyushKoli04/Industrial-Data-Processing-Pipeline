"""Generate the ten synthetic Phase 1 benchmark documents.

The files contain no personal data. They are intentionally simple so that the
pipeline can be exercised end to end without shipping scanned paper.
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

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


def _font(size: int) -> ImageFont.FreeTypeFont:
    """Load a usable TrueType font at the requested size, falling back to Pillow's default."""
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
) -> Path:
    """Render lines of text onto a synthetic page image and save it to path."""
    image = Image.new("RGB", size, paper)
    draw = ImageDraw.Draw(image)
    font = _font(52)
    title_font = _font(64)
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
        image = image.rotate(rotate, expand=False, fillcolor="white")
    image.save(path)
    return path


def text_pdf(path: Path, pages: int = 1, label: str = "INVOICE") -> Path:
    """Generate a PDF containing embedded invoice text across one or more pages."""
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
    """Wrap a raster image inside a single-page PDF with no text layer."""
    document = fitz.open()
    page = document.new_page(width=595, height=421)
    page.insert_image(page.rect, filename=str(image_path))
    document.save(path)
    document.close()
    return path


def mixed_pdf(path: Path, image_path: Path) -> Path:
    """Create a two-page PDF with one embedded-text page and one scanned image page."""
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


def build_fixtures(directory: Path | None = None) -> list[dict[str, str]]:
    """Generate all synthetic Phase 1 benchmark documents in the target directory."""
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

    fixtures: list[dict[str, str]] = []

    def add(name: str, path: Path, note: str) -> None:
        """Append a generated fixture entry to the manifest list."""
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
    """Build the synthetic fixtures in FIXTURE_DIR and print a summary."""
    fixtures = build_fixtures()
    print(f"Wrote {len(fixtures)} fixtures to {FIXTURE_DIR}")
    for item in fixtures:
        print(f"  {item['name']:<32} {item['note']}")


if __name__ == "__main__":
    main()
