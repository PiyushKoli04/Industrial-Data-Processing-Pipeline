from __future__ import annotations

import re
import shutil
import tempfile
import threading
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pytesseract
from PIL import Image
from pytesseract import Output

LITEPARSE_MODEL = "ocria-nano"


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
    psm: int | None = 3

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


def _to_gray(image: np.ndarray) -> np.ndarray:
    if image.ndim == 2:
        return image
    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def _numeric_word_count(result: PageOcr) -> int:
    return sum(1 for word in result.words if any(ch.isdigit() for ch in word.text))


def _should_try_columnar(result: PageOcr) -> bool:
    """Numeric-heavy pages are usually tables where PSM 11 reads columns."""
    word_count = len(result.words)
    if word_count < 20:
        return False
    numeric = _numeric_word_count(result)
    return numeric >= 8 and numeric / float(word_count) >= 0.12


def _columnar_score(result: PageOcr) -> tuple[int, int, float, int]:
    return (
        _numeric_word_count(result),
        len(result.words),
        result.confidence,
        len(result.text),
    )


def _bbox_area(bbox: tuple[float, float, float, float]) -> float:
    return max(0.0, bbox[2] - bbox[0]) * max(0.0, bbox[3] - bbox[1])


def _overlap_ratio(
    first: tuple[float, float, float, float],
    second: tuple[float, float, float, float],
) -> float:
    x0 = max(first[0], second[0])
    y0 = max(first[1], second[1])
    x1 = min(first[2], second[2])
    y1 = min(first[3], second[3])
    intersection = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    smallest = min(_bbox_area(first), _bbox_area(second))
    return intersection / smallest if smallest > 0 else 0.0


def _word_height(word: OcrWord) -> float:
    return max(1.0, word.bbox[3] - word.bbox[1])


def _median_height(words: list[OcrWord]) -> float:
    heights = sorted(_word_height(word) for word in words)
    return heights[len(heights) // 2] if heights else 1.0


def _is_junk_box(word: OcrWord, median_height: float) -> bool:
    """True for scanner artefacts: huge boxes or pure punctuation."""
    if _word_height(word) > 2.6 * median_height:
        return True
    return not any(ch.isalnum() for ch in word.text)


def _merge_extra_words(
    primary: list[OcrWord], extra: list[OcrWord]
) -> list[OcrWord]:
    """Add words the thresholded pass missed, replacing junk boxes.

    Spiral binding and stamps produce oversized boxes that swallow real text
    on the binary pass. When a display-image word sits fully inside such a
    box, it is trusted and the junk box is dropped.
    """
    if not primary or not extra:
        return list(primary)
    median_height = _median_height(primary)
    merged = list(primary)
    for word in extra:
        text = word.text.strip()
        if not text or not any(ch.isalnum() for ch in text):
            continue
        overlaps = [
            (ratio, existing)
            for existing in primary
            if (ratio := _overlap_ratio(word.bbox, existing.bbox)) >= 0.55
        ]
        if overlaps:
            enclosed = all(
                ratio >= 0.8
                and (
                    _is_junk_box(existing, median_height)
                    or (
                        existing.bbox[2] - existing.bbox[0] > 4.0 * median_height
                        and word.bbox[2] - word.bbox[0]
                        < 0.6 * (existing.bbox[2] - existing.bbox[0])
                    )
                )
                for ratio, existing in overlaps
            )
            if not enclosed:
                continue
            for _ratio, existing in overlaps:
                if existing in merged:
                    merged.remove(existing)
            if word.confidence < 0.2 and not any(ch.isdigit() for ch in text):
                continue
        elif word.confidence < 0.2:
            continue
        merged.append(word)
    return merged


_FILL_TOKEN = re.compile(
    r"(?:[YN]|\d{1,3}|\d{1,2}\s*[/\\\-.]\s*\D{0,2}\d{1,2})",
    re.IGNORECASE,
)
_ANCHOR_DATE = re.compile(
    r"^\D{0,2}\d{1,2}\s*[/\\\-.]\s*\D{0,2}\d{1,2}\D{0,2}$",
    re.IGNORECASE,
)
_ANCHOR_CODE = re.compile(
    r"^[A-Za-z0-9]{1,4}\s*-\s*[A-Za-z0-9]{2,4}$",
    re.IGNORECASE,
)


def _clean_fill_token(text: str) -> str:
    return re.sub(r"^[^A-Za-z0-9]+|[^A-Za-z0-9]+$", "", text or "")


def _anchor_kind(text: str) -> str | None:
    token = _clean_fill_token(text)
    if _ANCHOR_DATE.fullmatch(token):
        return "date"
    if _ANCHOR_CODE.fullmatch(token):
        return "code"
    return None


def _normalise_anchor_text(text: str, kind: str) -> str:
    token = _clean_fill_token(text)
    if kind != "code" or "-" not in token:
        return token
    prefix, _, suffix = token.rpartition("-")
    if any(ch.isdigit() or ch in "Il" for ch in suffix):
        suffix = suffix.translate(str.maketrans({"O": "0", "o": "0", "I": "1", "l": "1"}))
    return f"{prefix}-{suffix}"


def _anchor_quality(kind: str, text: str) -> tuple[int, ...]:
    """Score how much a date/code token looks like clean printed text."""
    digits = sum(1 for ch in text if ch.isdigit())
    if kind == "date":
        clean = all(ch.isdigit() or ch in "/-." for ch in text)
        return (int(clean), digits, len(text))
    alnum = "".join(ch for ch in text if ch.isalnum())
    prefix = int(bool(re.match(r"^[A-Za-z]{1,4}-", text)))
    return (int(all(ch.isalnum() or ch == "-" for ch in text)), digits, prefix, len(alnum))


def _upgrade_anchor_words(
    primary: list[OcrWord], extra: list[OcrWord]
) -> list[OcrWord]:
    """Replace noisy date/code cells with a cleaner read from another pass."""
    merged = list(primary)
    for candidate in extra:
        raw = _clean_fill_token(candidate.text)
        kind = _anchor_kind(raw)
        if kind is None:
            continue
        text = _normalise_anchor_text(raw, kind)
        best_index = -1
        best_ratio = 0.0
        for index, existing in enumerate(merged):
            existing_text = _clean_fill_token(existing.text)
            existing_kind = _anchor_kind(existing_text)
            if existing_kind != kind and not (
                kind == "code" and existing_text.isdigit() and len(existing_text) <= 4
            ):
                continue
            ratio = _overlap_ratio(candidate.bbox, existing.bbox)
            if ratio > best_ratio:
                best_ratio = ratio
                best_index = index
        if best_index < 0 or best_ratio < 0.5:
            continue
        current = _normalise_anchor_text(merged[best_index].text, kind)
        current_score = _anchor_quality(kind, current) + (
            merged[best_index].confidence,
        )
        candidate_score = _anchor_quality(kind, text) + (candidate.confidence,)
        if candidate_score <= current_score:
            continue
        merged[best_index] = OcrWord(
            text=text,
            bbox=candidate.bbox,
            confidence=candidate.confidence,
        )
    return merged


def _merge_fill_words(
    primary: list[OcrWord],
    extra: list[OcrWord],
    page_width: float | None = None,
) -> list[OcrWord]:
    """Fill isolated table cells (Y/N, quantities, dates) from a second pass.

    PSM 6 keeps line order but often sees short cells that PSM 11 skips.
    Only tokens that are unambiguous on their own are merged, and only when
    they do not overlap an existing word. Tokens hugging the page edge are
    scanner noise rather than table cells.
    """
    if not primary or not extra:
        return list(primary)
    merged = list(primary)
    for word in extra:
        token = _clean_fill_token(word.text)
        if (
            not token
            or word.confidence < 0.2
            or not _FILL_TOKEN.fullmatch(token)
        ):
            continue
        if token.upper() in {"Y", "N"}:
            token = token.upper()
        if page_width:
            center_x = (word.bbox[0] + word.bbox[2]) / 2.0
            if center_x < 0.015 * page_width or center_x > 0.985 * page_width:
                continue
        if any(_overlap_ratio(word.bbox, existing.bbox) >= 0.3 for existing in primary):
            continue
        merged.append(
            OcrWord(
                text=token,
                bbox=word.bbox,
                confidence=word.confidence,
            )
        )
    return merged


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

    def extract_page(
        self,
        image: np.ndarray,
        display_image: np.ndarray | None = None,
    ) -> PageOcr:
        """Run Tesseract on a page image.

        PSM 3 is good for ordinary documents. Dense tables and ledgers lose
        most of their numeric columns under PSM 3, so numeric-heavy pages are
        also read with PSM 11 and the stronger candidate wins. When a clean
        display image is available, non-overlapping PSM 11 words from it are
        merged in to recover codes that thresholding washed out. A short-cell
        PSM 6 pass then fills isolated Y/N marks, quantities and dates that
        PSM 11 skips.

        ``display_image`` is the unobstructed page image supplied by the
        ingestion pipeline; it has the same dimensions as ``image``.
        """
        self._ensure_ready()
        if image.ndim == 3:
            image = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)

        primary = self._run(image, psm=3)
        if len(primary.words) < 3 or len(primary.text) < 12:
            sparse = self._run(image, psm=6)
            primary_score = (len(primary.words), primary.confidence, len(primary.text))
            sparse_score = (len(sparse.words), sparse.confidence, len(sparse.text))
            primary = sparse if sparse_score > primary_score else primary

        if not _should_try_columnar(primary):
            return primary

        columnar = self._run(image, psm=11)
        if _columnar_score(columnar) <= _columnar_score(primary):
            return primary

        merged = list(columnar.words)
        candidates: list[OcrWord] = []
        display_gray = None
        if display_image is not None:
            display_gray = _to_gray(display_image)
            extra = self._run(display_gray, psm=11)
            candidates.extend(extra.words)
            merged = _merge_extra_words(merged, extra.words)
        fill = self._run(image, psm=6)
        candidates.extend(fill.words)
        merged = _merge_fill_words(merged, fill.words, float(image.shape[1]))
        if display_gray is not None:
            fill = self._run(display_gray, psm=6)
            candidates.extend(fill.words)
            merged = _merge_fill_words(merged, fill.words, float(image.shape[1]))
        merged = _upgrade_anchor_words(merged, candidates)
        if merged == columnar.words:
            return columnar
        confidence = (
            sum(word.confidence for word in merged) / len(merged) if merged else 0.0
        )
        return PageOcr(
            text=columnar.text,
            words=merged,
            confidence=confidence,
            engine="tesseract",
            psm=11,
        )


def _installed_ocria_model():
    try:
        from liteparse import models
    except Exception:
        return None
    try:
        for installed in models.list():
            if installed.name == LITEPARSE_MODEL and installed.complete:
                return installed
    except Exception:
        return None
    return None


def ocria_model_status() -> tuple[bool, str]:
    """Return whether LiteParse's OCRia-nano handwriting model is usable."""
    try:
        import liteparse  # noqa: F401
    except Exception:
        return False, "LiteParse is not installed. Run: pip install liteparse"

    model = _installed_ocria_model()
    if model is None:
        return (
            False,
            "OCRia-nano is not installed. Run: lit models pull ocria-nano",
        )
    return True, f"OCRia-nano {model.version or 'unknown'} at {model.path}"


def _split_item_words(
    item: Any,
    scale_x: float,
    scale_y: float,
    confidence: float,
) -> list[OcrWord]:
    """Fallback word boxes for engines that only return line-level boxes.

    OCRia normally emits measured word boxes. If a page does not, splitting the
    line proportionally by token length keeps label/value extraction working.
    """
    tokens = (getattr(item, "text", "") or "").split()
    if not tokens:
        return []

    x0 = float(item.x) * scale_x
    y0 = float(item.y) * scale_y
    width = float(item.width) * scale_x
    height = float(item.height) * scale_y
    if width <= 0 or height <= 0:
        return []

    weights = [max(1, len(token)) for token in tokens]
    total_weight = float(sum(weights))
    cursor = x0
    words: list[OcrWord] = []
    for token, weight in zip(tokens, weights, strict=True):
        token_width = width * weight / total_weight
        words.append(
            OcrWord(
                text=token,
                bbox=(cursor, y0, cursor + token_width, y0 + height),
                confidence=confidence,
            )
        )
        cursor += token_width
    return words


class LiteParseEngine:
    """OCRia-nano adapter that returns text, word boxes and confidence.

    OCRia is a compact ONNX handwriting/printed-text OCR model bundled through
    LiteParse. It is much better than Tesseract on handwriting but is optional:
    ``get_engine`` only selects it when the model package is installed.
    """

    def __init__(
        self,
        *,
        backend: str = LITEPARSE_MODEL,
        language: str = "eng",
        timeout: int = 120,
        fallback: TesseractEngine | None = None,
    ) -> None:
        self.backend = backend
        self.language = language
        self.timeout = timeout
        self.fallback = fallback
        self._parser: Any = None
        self._checked = False
        self._version = ""
        self._lock = threading.Lock()
        # LiteParse loads the OCRia table/layout model by default. The app only
        # consumes OCR text and word boxes (its own table detector runs later),
        # so skip LayoutNet by pointing it at a missing weights file. LiteParse
        # treats unloadable weights as unavailable; this roughly halves OCR time.
        self._table_model = str(
            Path(tempfile.gettempdir()) / "docu-liteparse-no-table-model.onnx"
        )

    def _ensure_ready(self) -> None:
        if self._checked:
            return

        with self._lock:
            if self._checked:
                return

            try:
                from liteparse import LiteParse
            except Exception as exc:
                raise OcrUnavailableError(
                    "LiteParse is not installed. Run: pip install liteparse"
                ) from exc

            model = _installed_ocria_model()
            if model is None:
                raise OcrUnavailableError(
                    "The OCRia-nano handwriting model is not installed. "
                    "Run: lit models pull ocria-nano"
                )

            try:
                self._parser = LiteParse(
                    ocr_backend=self.backend,
                    ocr_language=self.language,
                    output_format="text",
                    emit_word_boxes=True,
                    max_pages=1,
                    num_workers=1,
                    continue_on_page_error=True,
                    table_model=self._table_model,
                    quiet=True,
                )
            except Exception as exc:
                raise OcrUnavailableError(
                    f"OCRia-nano could not be started: {exc}"
                ) from exc

            self._version = model.version or ""
            self._checked = True

    @property
    def version(self) -> str:
        self._ensure_ready()
        return self._version

    def extract_page(
        self,
        image: np.ndarray,
        display_image: np.ndarray | None = None,
    ) -> PageOcr:
        """Read one page with OCRia-nano, using the clean page image."""
        try:
            return self._extract_page(image, display_image)
        except OcrError:
            if self.fallback is None:
                raise
            # In auto mode a broken/unavailable model must not fail the job when
            # Tesseract is still present.
            return self.fallback.extract_page(image, display_image)

    def _extract_page(
        self,
        image: np.ndarray,
        display_image: np.ndarray | None,
    ) -> PageOcr:
        self._ensure_ready()
        if self._parser is None:
            raise OcrUnavailableError("OCRia-nano is not ready.")

        source = display_image if display_image is not None else image
        if source.ndim == 2:
            rgb = source
        elif source.shape[2] == 4:
            rgb = cv2.cvtColor(source, cv2.COLOR_BGRA2RGB)
        else:
            rgb = cv2.cvtColor(source, cv2.COLOR_BGR2RGB)

        height, width = rgb.shape[:2]
        with tempfile.TemporaryDirectory(prefix="docu-ocr-") as folder:
            path = Path(folder) / "page.png"
            Image.fromarray(rgb).save(path, format="PNG")
            try:
                parsed = self._parser.parse(path)
            except Exception as exc:
                raise OcrError(
                    f"OCRia-nano could not read this page: {exc}"
                ) from exc

        if not parsed.pages:
            raise OcrError("OCRia-nano returned no page data.")

        page = parsed.pages[0]
        scale_x = width / page.width if page.width else 1.0
        scale_y = height / page.height if page.height else 1.0

        words: list[OcrWord] = []
        for item in page.text_items:
            raw_confidence = getattr(item, "confidence", None)
            confidence = 1.0 if raw_confidence is None else float(raw_confidence)
            confidence = max(0.0, min(1.0, confidence))

            if item.words:
                for word in item.words:
                    text = (word.text or "").strip()
                    if not text:
                        continue
                    x0 = max(0.0, min(float(width), float(word.x) * scale_x))
                    y0 = max(0.0, min(float(height), float(word.y) * scale_y))
                    x1 = max(
                        0.0,
                        min(float(width), (float(word.x) + float(word.width)) * scale_x),
                    )
                    y1 = max(
                        0.0,
                        min(
                            float(height),
                            (float(word.y) + float(word.height)) * scale_y,
                        ),
                    )
                    if x1 <= x0 or y1 <= y0:
                        continue
                    words.append(
                        OcrWord(
                            text=text,
                            bbox=(x0, y0, x1, y1),
                            confidence=confidence,
                        )
                    )
            else:
                words.extend(
                    _split_item_words(item, scale_x, scale_y, confidence)
                )

        text = (page.text or "").strip()
        if not text and words:
            text = " ".join(word.text for word in words)

        aggregate = (
            sum(word.confidence for word in words) / len(words) if words else 0.0
        )
        return PageOcr(
            text=text,
            words=words,
            confidence=aggregate,
            engine=LITEPARSE_MODEL,
            psm=None,
        )


class HybridEngine:
    """Tesseract first for confident printed text, OCRia for the rest.

    OCRia is accurate but CPU-heavy on small instances. Tesseract reads clean
    printed pages in a fraction of the time, so ``auto`` uses it first and only
    invokes OCRia when Tesseract fails or reports low confidence (typically
    handwriting or a poor scan).
    """

    def __init__(
        self,
        fast: TesseractEngine,
        accurate: LiteParseEngine,
        *,
        confidence_threshold: float = 0.93,
        min_words: int = 3,
    ) -> None:
        self.fast = fast
        self.accurate = accurate
        self.confidence_threshold = max(0.0, min(1.0, confidence_threshold))
        self.min_words = max(1, min_words)

    def _is_confident(self, result: PageOcr) -> bool:
        return (
            result.word_count >= self.min_words
            and result.confidence >= self.confidence_threshold
            and len(result.text.strip()) >= 12
        )

    def extract_page(
        self,
        image: np.ndarray,
        display_image: np.ndarray | None = None,
    ) -> PageOcr:
        fast_result: PageOcr | None = None
        try:
            fast_result = self.fast.extract_page(image, display_image)
        except OcrError:
            fast_result = None

        if fast_result is not None and self._is_confident(fast_result):
            return fast_result

        try:
            accurate_result = self.accurate.extract_page(image, display_image)
        except OcrError:
            if fast_result is not None:
                return fast_result
            raise

        if accurate_result.text.strip() or accurate_result.words:
            return accurate_result
        if fast_result is not None:
            return fast_result
        return accurate_result


OcrEngine = TesseractEngine | LiteParseEngine | HybridEngine

_ENGINE_CACHE: dict[tuple[str, str, str, str], OcrEngine] = {}
_ENGINE_LOCK = threading.Lock()


def get_engine(config: dict[str, Any] | None = None) -> OcrEngine:
    """Select OCRia-nano when available, otherwise fall back to Tesseract.

    ``OCR_BACKEND=auto`` (default) uses Tesseract first for confident printed
    text, then OCRia-nano for handwriting or uncertain pages. It keeps
    Tesseract as a per-page fallback. ``OCR_BACKEND=ocria-nano`` requires OCRia
    for every page. ``OCR_BACKEND=tesseract`` keeps the previous
    printed-text-only behaviour.
    """
    config = config or {}
    raw_backend = str(config.get("OCR_BACKEND") or "auto").strip().lower()
    backend = raw_backend.replace("_", "-")
    language = str(config.get("OCR_LANGUAGE", "eng"))
    timeout = int(config.get("OCR_TIMEOUT", 120))
    tesseract = TesseractEngine(
        binary=find_tesseract(config.get("TESSERACT_CMD") or ""),
        language=language,
        timeout=timeout,
    )

    if backend in {"tesseract", ""}:
        return tesseract

    if backend not in {"auto", "ocria", "ocria-nano", "liteparse"}:
        raise OcrUnavailableError(
            f"Unknown OCR_BACKEND '{raw_backend}'. "
            "Use auto, ocria-nano or tesseract."
        )

    available, detail = ocria_model_status()
    if not available:
        if backend == "auto":
            return tesseract
        raise OcrUnavailableError(
            f"{detail} Set OCR_BACKEND=tesseract to use Tesseract instead."
        )

    if backend == "auto":
        threshold = float(config.get("OCR_FAST_CONFIDENCE", 0.93))
        key = (LITEPARSE_MODEL, language, "auto", f"{threshold:.3f}")
    else:
        threshold = 0.0
        key = (LITEPARSE_MODEL, language, "explicit", "0")

    with _ENGINE_LOCK:
        engine = _ENGINE_CACHE.get(key)
        if engine is None:
            accurate = LiteParseEngine(
                backend=LITEPARSE_MODEL,
                language=language,
                timeout=timeout,
            )
            if backend == "auto":
                engine = HybridEngine(
                    tesseract,
                    accurate,
                    confidence_threshold=threshold,
                )
            else:
                engine = accurate
            _ENGINE_CACHE[key] = engine
        return engine
