from __future__ import annotations

import shutil
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytesseract
from pytesseract import Output


class OcrError(Exception):
    """A page could not be read by the OCR engine."""


class OcrUnavailableError(OcrError):
    """The OCR engine or its English language data is not installed."""


@dataclass(frozen=True)
class OcrWord:
    text: str
    bbox: tuple[float, float, float, float]
    confidence: float


@dataclass
class PageOcr:
    text: str
    words: list[OcrWord] = field(default_factory=list)
    confidence: float = 0.0
    engine: str = "tesseract"
    psm: int = 3

    @property
    def word_count(self) -> int:
        return len(self.words)


def tesseract_candidates(configured: str = "") -> list[str]:
    candidates: list[str] = []
    if configured:
        candidates.append(configured.strip())

    found = shutil.which("tesseract")
    if found:
        candidates.append(found)

    home = Path.home()
    local = Path.home() / "AppData" / "Local" / "Programs"
    candidates.extend(
        [
            r"C:\Program Files\Tesseract-OCR\tesseract.exe",
            r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
            str(local / "Tesseract-OCR" / "tesseract.exe"),
            str(home / "AppData" / "Local" / "Programs" / "Tesseract-OCR" / "tesseract.exe"),
        ]
    )
    return candidates


def find_tesseract(configured: str = "") -> Path | None:
    for candidate in tesseract_candidates(configured):
        path = Path(candidate).expanduser()
        if path.is_file():
            return path
    return None


class TesseractEngine:
    """Tesseract adapter that returns text, word boxes and confidence."""

    def __init__(
        self,
        binary: str | Path | None = None,
        language: str = "eng",
        timeout: int = 120,
    ) -> None:
        self.binary = Path(binary) if binary else None
        self.language = language
        self.timeout = timeout
        self._checked = False
        self._version = ""

    def _ensure_ready(self) -> None:
        if self._checked:
            return

        binary = self.binary or find_tesseract()
        if binary is None:
            raise OcrUnavailableError(
                "Tesseract was not found. Install Tesseract OCR and set TESSERACT_CMD."
            )
        if not Path(binary).is_file():
            raise OcrUnavailableError(
                "The configured Tesseract executable does not exist. Check TESSERACT_CMD."
            )

        pytesseract.pytesseract.tesseract_cmd = str(binary)
        try:
            self._version = str(pytesseract.get_tesseract_version())
            languages = pytesseract.get_languages(config="")
        except pytesseract.TesseractNotFoundError as exc:
            raise OcrUnavailableError(
                "Tesseract could not be started. Check TESSERACT_CMD."
            ) from exc
        except Exception as exc:  # pragma: no cover - varies by build
            raise OcrUnavailableError(f"Tesseract could not be inspected: {exc}") from exc

        if self.language not in languages:
            raise OcrUnavailableError(
                f"Tesseract is installed but the '{self.language}' language data was not found. "
                "Install eng.traineddata or add it to the tessdata folder."
            )

        self.binary = Path(binary)
        self._checked = True

    @property
    def version(self) -> str:
        self._ensure_ready()
        return self._version

    def _run(self, image: np.ndarray, psm: int) -> PageOcr:
        try:
            data: dict[str, Any] = pytesseract.image_to_data(
                image,
                lang=self.language,
                config=f"--psm {psm}",
                output_type=Output.DICT,
                timeout=self.timeout,
            )
        except RuntimeError as exc:
            raise OcrError("OCR timed out while reading this page.") from exc
        except pytesseract.TesseractError as exc:
            message = str(exc)
            if "empty page" in message.lower():
                return PageOcr(text="", words=[], confidence=0.0, psm=psm)
            raise OcrError(f"Tesseract could not read this page: {message}") from exc
        except OSError as exc:
            raise OcrUnavailableError(
                "Tesseract could not be started. Check TESSERACT_CMD."
            ) from exc

        words: list[OcrWord] = []
        lines: OrderedDict[tuple[int, int, int], list[str]] = OrderedDict()

        count = len(data.get("text", []))
        for index in range(count):
            text = (data["text"][index] or "").strip()
            if not text:
                continue
            try:
                confidence = float(data["conf"][index])
            except (TypeError, ValueError):
                confidence = -1.0
            if confidence < 0:
                continue

            left = int(data["left"][index])
            top = int(data["top"][index])
            width = int(data["width"][index])
            height = int(data["height"][index])
            if width <= 0 or height <= 0:
                continue

            words.append(
                OcrWord(
                    text=text,
                    bbox=(left, top, left + width, top + height),
                    confidence=max(0.0, min(1.0, confidence / 100.0)),
                )
            )
            line_key = (
                int(data["block_num"][index]),
                int(data["par_num"][index]),
                int(data["line_num"][index]),
            )
            lines.setdefault(line_key, []).append(text)

        text = "\n".join(" ".join(parts) for parts in lines.values()).strip()
        aggregate = (
            sum(word.confidence for word in words) / len(words) if words else 0.0
        )
        return PageOcr(
            text=text,
            words=words,
            confidence=aggregate,
            engine="tesseract",
            psm=psm,
        )

    def extract_page(self, image: np.ndarray) -> PageOcr:
        """Run Tesseract on a page image, retrying PSM 6 for sparse pages."""
        self._ensure_ready()
        if image.ndim == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

        primary = self._run(image, psm=3)
        if len(primary.words) >= 3 and len(primary.text) >= 12:
            return primary

        fallback = self._run(image, psm=6)
        primary_score = (len(primary.words), primary.confidence, len(primary.text))
        fallback_score = (len(fallback.words), fallback.confidence, len(fallback.text))
        return fallback if fallback_score > primary_score else primary


def get_engine(config: dict[str, Any] | None = None) -> TesseractEngine:
    config = config or {}
    binary = config.get("TESSERACT_CMD") or ""
    return TesseractEngine(
        binary=find_tesseract(binary),
        language=config.get("OCR_LANGUAGE", "eng"),
        timeout=int(config.get("OCR_TIMEOUT", 120)),
    )
