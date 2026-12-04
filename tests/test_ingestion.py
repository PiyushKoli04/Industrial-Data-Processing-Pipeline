from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from services.ingestion import (
    IngestionError,
    ingest_document,
    iter_document_pages,
    validate_document_file,
)
from services.ocr import OcrUnavailableError, TesseractEngine, find_tesseract
from tests.helpers import make_image, make_scanned_pdf, make_text_pdf


def engine_or_skip() -> TesseractEngine:
    binary = find_tesseract()
    if binary is None:
        pytest.skip("Tesseract is not installed in this environment.")
    engine = TesseractEngine(binary=binary)
    try:
        engine.version
    except OcrUnavailableError as exc:
        pytest.skip(str(exc))
    return engine


def test_embedded_pdf_text_skips_ocr(tmp_path):
    pdf = make_text_pdf(tmp_path / "digital.pdf", pages=2)
    info = validate_document_file(pdf, "pdf", 10 * 1024 * 1024)
    assert info.page_count == 2

    pages = ingest_document(pdf, "pdf", engine=None, dpi=150)
    assert len(pages) == 2
    assert all(page.engine == "embedded" for page in pages)
    assert all(page.text for page in pages)
    assert all(len(page.words) >= 5 for page in pages)
    assert all(page.confidence == 1.0 for page in pages)
    assert pages[0].width > 0 and pages[0].height > 0


def test_scanned_pdf_uses_ocr(tmp_path):
    engine = engine_or_skip()
    image_path = make_image(tmp_path / "scan.png", ["SCANNED RECEIPT", "Total 99.50"])
    pdf = make_scanned_pdf(tmp_path / "scan.pdf", image_path)

    info = validate_document_file(pdf, "pdf", 10 * 1024 * 1024)
    assert info.page_count == 1

    pages = ingest_document(pdf, "pdf", engine=engine, dpi=200)
    assert len(pages) == 1
    assert pages[0].engine == "tesseract"
    assert "SCANNED" in pages[0].text.upper()
    assert pages[0].confidence > 0.5
    assert pages[0].preprocessing == ["deskew", "denoise", "adaptive-threshold"]


def test_png_and_jpg_images(tmp_path):
    engine = engine_or_skip()
    png = make_image(tmp_path / "form.png", ["APPLICATION FORM", "Name Navin"])
    jpg = make_image(tmp_path / "receipt.jpg", ["RECEIPT", "Total 45.00"])

    for path in (png, jpg):
        extension = path.suffix.lstrip(".")
        info = validate_document_file(path, extension, 10 * 1024 * 1024)
        assert info.page_count == 1
        pages = ingest_document(path, extension, engine=engine)
        assert len(pages) == 1
        assert pages[0].engine == "tesseract"
        assert pages[0].text


def test_tiff_pages_are_all_processed(tmp_path):
    engine = engine_or_skip()
    first = Image.open(make_image(tmp_path / "one.png", ["PAGE ONE", "Alpha"]))
    second = Image.open(make_image(tmp_path / "two.png", ["PAGE TWO", "Beta"]))
    tiff = tmp_path / "batch.tiff"
    first.save(tiff, save_all=True, append_images=[second])

    info = validate_document_file(tiff, "tiff", 10 * 1024 * 1024)
    assert info.page_count == 2
    pages = ingest_document(tiff, "tiff", engine=engine)
    assert len(pages) == 2
    assert "ONE" in pages[0].text.upper()
    assert "TWO" in pages[1].text.upper()


def test_corrupt_pdf_is_rejected(tmp_path):
    path = tmp_path / "broken.pdf"
    path.write_bytes(b"%PDF-1.4\nthis is not a real PDF")
    with pytest.raises(IngestionError, match="damaged|could not be read"):
        validate_document_file(path, "pdf", 10 * 1024 * 1024)


def test_extension_content_mismatch_is_rejected(tmp_path):
    path = tmp_path / "not_really.jpg"
    image = Image.new("RGB", (300, 200), "white")
    image.save(path, format="PNG")
    with pytest.raises(IngestionError, match="does not match"):
        validate_document_file(path, "jpg", 10 * 1024 * 1024)


def test_oversized_file_is_rejected(tmp_path):
    pdf = make_text_pdf(tmp_path / "small.pdf")
    with pytest.raises(IngestionError, match="larger"):
        validate_document_file(pdf, "pdf", max_bytes=10)


def test_empty_file_is_rejected(tmp_path):
    path = tmp_path / "empty.pdf"
    path.write_bytes(b"")
    with pytest.raises(IngestionError, match="empty"):
        validate_document_file(path, "pdf", 10 * 1024 * 1024)


def test_invalid_page_limit_is_rejected(tmp_path):
    pdf = make_text_pdf(tmp_path / "two.pdf", pages=2)
    with pytest.raises(IngestionError, match="limit"):
        validate_document_file(pdf, "pdf", 10 * 1024 * 1024, max_pages=1)


def test_image_requires_ocr_engine(tmp_path):
    image = make_image(tmp_path / "scan.png")
    with pytest.raises(OcrUnavailableError):
        list(iter_document_pages(image, "png", engine=None))
