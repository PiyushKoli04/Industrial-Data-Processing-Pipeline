from __future__ import annotations

import numpy as np
import pytest

from services.ocr import (
    LiteParseEngine,
    OcrUnavailableError,
    TesseractEngine,
    find_tesseract,
    ocria_model_status,
)
from tests.helpers import load_font
from PIL import Image, ImageDraw


def clean_page() -> np.ndarray:
    image = Image.new("RGB", (1200, 620), "white")
    draw = ImageDraw.Draw(image)
    font = load_font(54)
    draw.text((70, 60), "INVOICE 1042", fill="black", font=font)
    draw.text((70, 165), "Bluepeak Supplies", fill="black", font=font)
    draw.text((70, 300), "Total 120.00", fill="black", font=font)
    return np.array(image)[:, :, ::-1].copy()


def engine_or_skip() -> TesseractEngine:
    binary = find_tesseract()
    if binary is None:
        pytest.skip("Tesseract is not installed in this environment.")
    engine = TesseractEngine(binary=binary, language="eng")
    try:
        engine.version
    except OcrUnavailableError as exc:
        pytest.skip(str(exc))
    return engine


def test_tesseract_reads_a_clean_page():
    engine = engine_or_skip()
    result = engine.extract_page(clean_page())

    assert result.engine == "tesseract"
    assert result.psm in {3, 6}
    assert "INVOICE" in result.text.upper()
    assert "1042" in result.text
    assert len(result.words) >= 4
    assert 0.5 < result.confidence <= 1.0
    for word in result.words:
        x0, y0, x1, y1 = word.bbox
        assert 0 <= x0 < x1 <= 1200
        assert 0 <= y0 < y1 <= 620


def test_missing_tesseract_has_a_clear_error(tmp_path):
    engine = TesseractEngine(binary=tmp_path / "missing-tesseract.exe")
    with pytest.raises(OcrUnavailableError, match="does not exist|not found"):
        engine.extract_page(clean_page())


def test_ocria_nano_reads_a_clean_page():
    pytest.importorskip("liteparse")
    available, detail = ocria_model_status()
    if not available:
        pytest.skip(detail)

    engine = LiteParseEngine()
    result = engine.extract_page(clean_page())

    assert result.engine == "ocria-nano"
    assert result.psm is None
    assert "INVOICE" in result.text.upper()
    assert "120.00" in result.text
    assert len(result.words) >= 4
    assert 0.5 < result.confidence <= 1.0
    for word in result.words:
        x0, y0, x1, y1 = word.bbox
        assert 0 <= x0 < x1 <= 1200
        assert 0 <= y0 < y1 <= 620
