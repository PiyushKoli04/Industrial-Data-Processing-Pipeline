from __future__ import annotations

import io
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover
    import fitz  # type: ignore[no-redef]

FONT_CANDIDATES = [
    Path(r"C:\Windows\Fonts\arial.ttf"),
    Path(r"C:\Windows\Fonts\segoeui.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
]


def load_font(size: int = 48) -> ImageFont.FreeTypeFont:
    for path in FONT_CANDIDATES:
        if path.is_file():
            return ImageFont.truetype(str(path), size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # pragma: no cover - very old Pillow
        return ImageFont.load_default()


def make_image(
    path: Path,
    lines: list[str] | None = None,
    size: tuple[int, int] = (1240, 760),
    rotate: float = 0.0,
    background: str = "white",
) -> Path:
    lines = lines or ["INVOICE 1042", "Bluepeak Supplies", "Total 120.00"]
    image = Image.new("RGB", size, background)
    draw = ImageDraw.Draw(image)
    font = load_font(50)
    y = 70
    for line in lines:
        draw.text((70, y), line, fill="#111111", font=font)
        y += 92
    if rotate:
        image = image.rotate(rotate, expand=False, fillcolor="white")
    image.save(path)
    return path


def image_bytes(lines: list[str] | None = None, size: tuple[int, int] = (1240, 760)) -> bytes:
    image = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(image)
    font = load_font(50)
    y = 70
    for line in lines or ["INVOICE 1042", "Total 120.00"]:
        draw.text((70, y), line, fill="#111111", font=font)
        y += 92
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def make_text_pdf(path: Path, pages: int = 1) -> Path:
    document = fitz.open()
    for index in range(pages):
        page = document.new_page(width=595, height=842)
        page.insert_text((60, 70), f"INVOICE {1042 + index}", fontsize=26)
        page.insert_text((60, 110), "Bluepeak Supplies", fontsize=18)
        page.insert_text((60, 145), "Date 2026-12-04", fontsize=16)
        page.insert_text((60, 190), "Item          Quantity      Total", fontsize=15)
        page.insert_text((60, 220), "Notebook            2         40.00", fontsize=15)
        page.insert_text((60, 250), "Shipping            1         10.00", fontsize=15)
        page.insert_text((60, 300), "Grand total 120.00", fontsize=18)
    document.save(path)
    document.close()
    return path


def make_scanned_pdf(path: Path, image_path: Path, size: tuple[float, float] = (595, 421)) -> Path:
    document = fitz.open()
    page = document.new_page(width=size[0], height=size[1])
    page.insert_image(page.rect, filename=str(image_path))
    document.save(path)
    document.close()
    return path


def pdf_bytes(pages: int = 1) -> bytes:
    document = fitz.open()
    for index in range(pages):
        page = document.new_page(width=595, height=842)
        page.insert_text((60, 70), f"INVOICE {1042 + index}", fontsize=26)
        page.insert_text((60, 110), "Bluepeak Supplies", fontsize=18)
        page.insert_text((60, 150), "Grand total 120.00", fontsize=18)
    payload = document.tobytes()
    document.close()
    return payload


def csrf_token(client) -> str:
    page = client.get("/")
    assert page.status_code == 200
    match = re.search(
        r'name="csrf-token" content="([^"]+)"',
        page.get_data(as_text=True),
    )
    assert match is not None
    return match.group(1)
