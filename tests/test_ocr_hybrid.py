from __future__ import annotations

import numpy as np

from services import ocr
from services.ocr import (
    HybridEngine,
    LiteParseEngine,
    OcrError,
    OcrWord,
    PageOcr,
    TesseractEngine,
    get_engine,
)


def _page(
    engine: str,
    confidence: float,
    *,
    words: int = 5,
    text: str = "Invoice total 120.00",
) -> PageOcr:
    return PageOcr(
        text=text,
        words=[
            OcrWord(text="word", bbox=(0.0, 0.0, 10.0, 10.0), confidence=confidence)
            for _ in range(words)
        ],
        confidence=confidence,
        engine=engine,
        psm=3 if engine == "tesseract" else None,
    )


class FakeEngine:
    def __init__(
        self, *, result: PageOcr | None = None, error: Exception | None = None
    ):
        self.result = result
        self.error = error
        self.calls = 0

    def extract_page(self, image, display_image=None):
        self.calls += 1
        if self.error is not None:
            raise self.error
        assert self.result is not None
        return self.result


def _image() -> np.ndarray:
    return np.zeros((20, 20, 3), dtype=np.uint8)


def test_confident_tesseract_skips_ocria():
    fast = FakeEngine(result=_page("tesseract", 0.96))
    accurate = FakeEngine(result=_page("ocria-nano", 0.99))
    engine = HybridEngine(fast, accurate)

    result = engine.extract_page(_image())

    assert result.engine == "tesseract"
    assert accurate.calls == 0


def test_low_confidence_tesseract_uses_ocria():
    fast = FakeEngine(result=_page("tesseract", 0.72, text="Luvoice total 1250.00"))
    accurate = FakeEngine(
        result=_page("ocria-nano", 0.98, text="Invoice total 1250.00")
    )
    engine = HybridEngine(fast, accurate)

    result = engine.extract_page(_image())

    assert result.engine == "ocria-nano"
    assert accurate.calls == 1


def test_sparse_tesseract_result_uses_ocria():
    fast = FakeEngine(result=_page("tesseract", 0.99, words=1, text="Hi"))
    accurate = FakeEngine(result=_page("ocria-nano", 0.95))
    engine = HybridEngine(fast, accurate)

    result = engine.extract_page(_image())

    assert result.engine == "ocria-nano"


def test_ocria_failure_returns_tesseract_best_effort():
    fast = FakeEngine(result=_page("tesseract", 0.60))
    accurate = FakeEngine(error=OcrError("OCRia failed"))
    engine = HybridEngine(fast, accurate)

    result = engine.extract_page(_image())

    assert result.engine == "tesseract"


def test_tesseract_failure_uses_ocria():
    fast = FakeEngine(error=OcrError("Tesseract is missing"))
    accurate = FakeEngine(result=_page("ocria-nano", 0.97))
    engine = HybridEngine(fast, accurate)

    result = engine.extract_page(_image())

    assert result.engine == "ocria-nano"


def test_empty_ocria_result_returns_tesseract():
    fast = FakeEngine(result=_page("tesseract", 0.60))
    accurate = FakeEngine(result=_page("ocria-nano", 0.0, words=0, text=""))
    engine = HybridEngine(fast, accurate)

    result = engine.extract_page(_image())

    assert result.engine == "tesseract"


def test_auto_engine_uses_hybrid_when_ocria_is_available(monkeypatch):
    monkeypatch.setattr(ocr, "_ENGINE_CACHE", {})
    monkeypatch.setattr(
        ocr, "ocria_model_status", lambda: (True, "OCRia-nano test model")
    )

    engine = get_engine(
        {
            "OCR_BACKEND": "auto",
            "OCR_LANGUAGE": "eng",
            "OCR_FAST_CONFIDENCE": 0.9,
            "OCR_TIMEOUT": 120,
            "TESSERACT_CMD": "",
        }
    )

    assert isinstance(engine, HybridEngine)
    assert engine.confidence_threshold == 0.9
    assert isinstance(engine.fast, TesseractEngine)
    assert isinstance(engine.accurate, LiteParseEngine)


def test_auto_engine_without_ocria_uses_tesseract(monkeypatch):
    monkeypatch.setattr(ocr, "_ENGINE_CACHE", {})
    monkeypatch.setattr(
        ocr,
        "ocria_model_status",
        lambda: (False, "OCRia-nano is not installed"),
    )

    engine = get_engine({"OCR_BACKEND": "auto", "TESSERACT_CMD": ""})

    assert isinstance(engine, TesseractEngine)


def test_explicit_ocria_engine_skips_the_tesseract_fast_path(monkeypatch):
    monkeypatch.setattr(ocr, "_ENGINE_CACHE", {})
    monkeypatch.setattr(
        ocr, "ocria_model_status", lambda: (True, "OCRia-nano test model")
    )

    engine = get_engine(
        {
            "OCR_BACKEND": "ocria-nano",
            "OCR_LANGUAGE": "eng",
            "OCR_TIMEOUT": 120,
            "TESSERACT_CMD": "",
        }
    )

    assert isinstance(engine, LiteParseEngine)
