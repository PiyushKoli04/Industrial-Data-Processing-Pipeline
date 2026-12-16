from __future__ import annotations

import numpy as np
import pytest

from services.ocr import (
    LiteParseEngine,
    OcrUnavailableError,
    OcrWord,
    TesseractEngine,
    _merge_fill_words,
    _upgrade_anchor_words,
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


def test_anchor_upgrade_prefers_cleaner_date():
    primary = [OcrWord(text="9/2", bbox=(200, 620, 270, 660), confidence=0.37)]
    candidates = [
        OcrWord(text="4/12", bbox=(190, 624, 269, 680), confidence=0.46),
        OcrWord(text="(9/12", bbox=(190, 624, 269, 680), confidence=0.83),
    ]
    merged = _upgrade_anchor_words(primary, candidates)
    assert [word.text for word in merged] == ["9/12"]


def test_anchor_upgrade_repairs_item_codes():
    primary = [
        OcrWord(text="T-O1", bbox=(306, 705, 387, 735), confidence=0.0),
        OcrWord(text="44", bbox=(345, 1625, 388, 1657), confidence=0.92),
    ]
    candidates = [
        OcrWord(text="T-Oll", bbox=(306, 705, 387, 735), confidence=0.87),
        OcrWord(text="M-44", bbox=(298, 1601, 388, 1658), confidence=0.87),
    ]
    merged = _upgrade_anchor_words(primary, candidates)
    assert [word.text for word in merged] == ["T-011", "M-44"]


def test_anchor_upgrade_rejects_noisier_date():
    primary = [OcrWord(text="9/7", bbox=(192, 1367, 259, 1408), confidence=0.21)]
    candidates = [OcrWord(text="9/'7", bbox=(192, 1367, 259, 1408), confidence=0.21)]
    merged = _upgrade_anchor_words(primary, candidates)
    assert [word.text for word in merged] == ["9/7"]


def test_fill_merge_adds_y_and_quantity_but_ignores_edge_noise():
    primary = [OcrWord(text="9/2", bbox=(200, 620, 270, 660), confidence=0.5)]
    extra = [
        OcrWord(text="y", bbox=(1520, 640, 1545, 680), confidence=0.9),
        OcrWord(text="3", bbox=(1030, 700, 1045, 730), confidence=0.9),
        OcrWord(text="7", bbox=(1730, 640, 1745, 670), confidence=0.9),
    ]
    merged = _merge_fill_words(primary, extra, page_width=1752)
    assert [word.text for word in merged] == ["9/2", "Y", "3"]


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
