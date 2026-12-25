from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import cv2
import numpy as np
from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover - older PyMuPDF
    import fitz  # type: ignore[no-redef]

from services.ocr import OcrEngine, OcrError, OcrUnavailableError
from services.preprocessing import image_mode, image_to_rgb, preprocess_page

MIN_TEXT_CHARS = 40
MIN_TEXT_WORDS = 5
MAX_PIXELS = 120_000_000
ALLOWED_IMAGE_FORMATS = {
    "jpg": {"JPEG", "MPO"},
    "jpeg": {"JPEG", "MPO"},
    "png": {"PNG"},
    "tif": {"TIFF"},
    "tiff": {"TIFF"},
}


class IngestionError(Exception):
    """A document could not be validated or converted into pages."""


@dataclass
class DocumentInfo:
    page_count: int
    kind: str
    extension: str


@dataclass
class IngestedPage:
    page_number: int
    width: int
    height: int
    text: str
    words: list[dict[str, object]]
    confidence: float
    engine: str
    image: np.ndarray
    psm: int | None = None
    skew_angle: float = 0.0
    preprocessing: list[str] = field(default_factory=list)

    @property
    def word_count(self) -> int:
        """Return the number of extracted words on this page."""
        return len(self.words)


def _normalise_extension(extension: str) -> str:
    """Lowercase a file extension and strip any leading dot."""
    return (extension or "").lower().lstrip(".")


def _image_to_array(image: Image.Image) -> np.ndarray:
    """Convert a Pillow image into a displayable RGB or grayscale array."""
    if image.mode in {"RGBA", "LA"} or (
        image.mode == "P" and "transparency" in image.info
    ):
        rgba = image.convert("RGBA")
        background = Image.new("RGBA", rgba.size, (255, 255, 255, 255))
        image = Image.alpha_composite(background, rgba).convert("RGB")
    elif image.mode == "P":
        image = image.convert("RGB")
    elif image.mode in {"1", "I", "I;16", "I;16B", "I;16L", "F"}:
        image = image.convert("L")
    elif image.mode not in {"L", "RGB"}:
        image = image.convert("RGB")

    return np.array(image)


def _ocr_bgr_from_array(image: np.ndarray) -> np.ndarray:
    """Convert an RGB image array to BGR for OpenCV while leaving grayscale arrays unchanged."""
    if image.ndim == 2:
        return image
    return cv2.cvtColor(image, cv2.COLOR_RGB2BGR)


def validate_document_file(
    path: Path,
    extension: str,
    max_bytes: int,
    max_pages: int = 100,
) -> DocumentInfo:
    """Validate type, size, integrity and page count before a job is queued."""
    extension = _normalise_extension(extension)
    path = Path(path)

    if not path.is_file():
        raise IngestionError("The uploaded file could not be found.")
    size = path.stat().st_size
    if size <= 0:
        raise IngestionError("The uploaded file is empty.")
    if size > max_bytes:
        raise IngestionError("The uploaded file is larger than the configured limit.")

    if extension == "pdf":
        with path.open("rb") as handle:
            header = handle.read(1024)
        if b"%PDF-" not in header:
            raise IngestionError("This file does not look like a valid PDF.")
        try:
            with fitz.open(path) as document:
                if document.needs_pass:
                    raise IngestionError(
                        "This PDF is password protected. Remove the password and try again."
                    )
                page_count = document.page_count
                if page_count == 0:
                    raise IngestionError("This PDF does not contain any pages.")
                if page_count > max_pages:
                    raise IngestionError(
                        f"This PDF has {page_count} pages. The limit is {max_pages}."
                    )
                # Touching the first page catches many truncated/corrupt files
                # that can still be opened as a document.
                page = document.load_page(0)
                if page.rect.width <= 0 or page.rect.height <= 0:
                    raise IngestionError("The first PDF page has invalid dimensions.")
        except IngestionError:
            raise
        except Exception as exc:
            raise IngestionError(
                "This PDF is damaged or could not be read."
            ) from exc
        return DocumentInfo(page_count=page_count, kind="pdf", extension=extension)

    if extension not in ALLOWED_IMAGE_FORMATS:
        raise IngestionError("Unsupported file type; use PDF, JPG, PNG, TIF or TIFF.")

    try:
        with Image.open(path) as image:
            detected = (image.format or "").upper()
            if detected not in ALLOWED_IMAGE_FORMATS[extension]:
                raise IngestionError(
                    f"The file content is {detected or 'unknown'}, which does not match .{extension}."
                )
            width, height = image.size
            if width <= 0 or height <= 0:
                raise IngestionError("The image has invalid dimensions.")
            if width * height > MAX_PIXELS:
                raise IngestionError("The image is too large to process safely.")
            page_count = getattr(image, "n_frames", 1) or 1
            if page_count > max_pages:
                raise IngestionError(
                    f"This image has {page_count} frames. The limit is {max_pages}."
                )
            image.verify()
    except IngestionError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise IngestionError("This image is damaged or could not be read.") from exc

    return DocumentInfo(page_count=page_count, kind="image", extension=extension)


def _word_models(
    words: list[tuple[float, float, float, float, str]],
    scale: float,
    width: int,
    height: int,
) -> list[dict[str, object]]:
    """Scale embedded PDF word boxes into clamped pixel coordinates with confidence 1.0."""
    models: list[dict[str, object]] = []
    for x0, y0, x1, y1, text in words:
        clean = (text or "").strip()
        if not clean:
            continue
        bx0 = max(0.0, min(float(width), x0 * scale))
        by0 = max(0.0, min(float(height), y0 * scale))
        bx1 = max(0.0, min(float(width), x1 * scale))
        by1 = max(0.0, min(float(height), y1 * scale))
        if bx1 <= bx0 or by1 <= by0:
            continue
        models.append(
            {
                "text": clean,
                "bbox": (bx0, by0, bx1, by1),
                "confidence": 1.0,
            }
        )
    return models


def _page_confidence(words: list[dict[str, object]]) -> float:
    """Return the mean confidence of a page's word dicts, or 0.0 if empty."""
    if not words:
        return 0.0
    total = sum(float(word["confidence"]) for word in words)
    return round(total / len(words), 5)


def _iter_pdf(
    path: Path,
    engine: OcrEngine | None,
    dpi: int,
    max_pages: int,
) -> Iterator[IngestedPage]:
    """Yield ingested PDF pages using embedded text when available and OCR otherwise."""
    try:
        document = fitz.open(path)
    except Exception as exc:
        raise IngestionError("This PDF is damaged or could not be read.") from exc

    try:
        if document.needs_pass:
            raise IngestionError(
                "This PDF is password protected. Remove the password and try again."
            )
        if document.page_count == 0:
            raise IngestionError("This PDF does not contain any pages.")
        if document.page_count > max_pages:
            raise IngestionError(
                f"This PDF has {document.page_count} pages. The limit is {max_pages}."
            )

        zoom = dpi / 72.0
        for page_number, page in enumerate(document, start=1):
            try:
                # Keep the text layer and rendered bitmap in the same coordinate
                # space. Pages stored with a rotation are viewed unrotated.
                if page.rotation:
                    page.set_rotation(0)

                raw_words = page.get_text("words", sort=True)
                embedded_words = [
                    (float(item[0]), float(item[1]), float(item[2]), float(item[3]), str(item[4]))
                    for item in raw_words
                ]
                embedded_text = page.get_text("text", sort=True).strip()
                has_text_layer = (
                    len(embedded_text) >= MIN_TEXT_CHARS
                    and len(embedded_words) >= MIN_TEXT_WORDS
                )

                pixmap = page.get_pixmap(
                    matrix=fitz.Matrix(zoom, zoom),
                    alpha=False,
                    colorspace=fitz.csRGB,
                )
                width, height = pixmap.width, pixmap.height
                rgb = np.frombuffer(pixmap.samples, dtype=np.uint8).reshape(
                    pixmap.height, pixmap.width, pixmap.n
                )
                if pixmap.n == 4:
                    rgb = rgb[:, :, :3]
                elif pixmap.n == 1:
                    rgb = np.repeat(rgb, 3, axis=2)

                if has_text_layer:
                    words = _word_models(embedded_words, zoom, width, height)
                    yield IngestedPage(
                        page_number=page_number,
                        width=width,
                        height=height,
                        text=embedded_text,
                        words=words,
                        confidence=_page_confidence(words),
                        engine="embedded",
                        image=rgb,
                        preprocessing=["embedded-pdf-text"],
                    )
                    continue

                if engine is None:
                    raise OcrUnavailableError(
                        "This page needs OCR but the OCR engine is not configured."
                    )

                bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
                preprocessed = preprocess_page(bgr)
                ocr = engine.extract_page(
                    preprocessed.ocr_image,
                    display_image=preprocessed.working,
                )
                display = image_to_rgb(preprocessed.working)
                words = [
                    {
                        "text": word.text,
                        "bbox": word.bbox,
                        "confidence": word.confidence,
                    }
                    for word in ocr.words
                ]
                yield IngestedPage(
                    page_number=page_number,
                    width=int(display.shape[1]),
                    height=int(display.shape[0]),
                    text=ocr.text,
                    words=words,
                    confidence=round(ocr.confidence, 5),
                    engine=ocr.engine,
                    image=display,
                    psm=ocr.psm,
                    skew_angle=preprocessed.skew_angle,
                    preprocessing=preprocessed.steps,
                )
            except (IngestionError, OcrUnavailableError, OcrError):
                raise
            except Exception as exc:
                raise IngestionError(
                    f"Page {page_number} could not be read: {type(exc).__name__}."
                ) from exc
    finally:
        document.close()


def _iter_image(
    path: Path,
    engine: OcrEngine | None,
    max_pages: int,
) -> Iterator[IngestedPage]:
    """Yield ingested pages by running preprocessing and OCR over each frame of an image."""
    try:
        image = Image.open(path)
    except (UnidentifiedImageError, OSError) as exc:
        raise IngestionError("This image is damaged or could not be read.") from exc

    try:
        frames = [frame.copy() for frame in ImageSequence.Iterator(image)]
    except (UnidentifiedImageError, OSError) as exc:
        image.close()
        raise IngestionError("This image is damaged or could not be read.") from exc

    if len(frames) > max_pages:
        image.close()
        raise IngestionError(f"This image has {len(frames)} frames. The limit is {max_pages}.")

    if engine is None:
        image.close()
        raise OcrUnavailableError("No OCR engine is configured for image documents.")

    try:
        for page_number, frame in enumerate(frames, start=1):
            try:
                working = ImageOps.exif_transpose(frame)
                array = _image_to_array(working)
                bgr = _ocr_bgr_from_array(array)
                preprocessed = preprocess_page(bgr)
                ocr = engine.extract_page(
                    preprocessed.ocr_image,
                    display_image=preprocessed.working,
                )
                display = image_to_rgb(preprocessed.working)
                words = [
                    {
                        "text": word.text,
                        "bbox": word.bbox,
                        "confidence": word.confidence,
                    }
                    for word in ocr.words
                ]
                yield IngestedPage(
                    page_number=page_number,
                    width=int(display.shape[1]),
                    height=int(display.shape[0]),
                    text=ocr.text,
                    words=words,
                    confidence=round(ocr.confidence, 5),
                    engine=ocr.engine,
                    image=display,
                    psm=ocr.psm,
                    skew_angle=preprocessed.skew_angle,
                    preprocessing=preprocessed.steps,
                )
            except (OcrUnavailableError, OcrError):
                raise
            except Exception as exc:
                raise IngestionError(
                    f"Page {page_number} could not be read: {type(exc).__name__}."
                ) from exc
    finally:
        image.close()


def iter_document_pages(
    path: Path,
    extension: str,
    engine: OcrEngine | None = None,
    dpi: int = 300,
    max_pages: int = 100,
) -> Iterator[IngestedPage]:
    """Yield normalized pages without retaining the whole document in memory."""
    extension = _normalise_extension(extension)
    if extension == "pdf":
        yield from _iter_pdf(Path(path), engine, dpi, max_pages)
    elif extension in ALLOWED_IMAGE_FORMATS:
        yield from _iter_image(Path(path), engine, max_pages)
    else:
        raise IngestionError("Unsupported file type; use PDF, JPG, PNG, TIF or TIFF.")


def ingest_document(
    path: Path,
    extension: str,
    engine: OcrEngine | None = None,
    dpi: int = 300,
    max_pages: int = 100,
) -> list[IngestedPage]:
    """Convenience wrapper used by tests and small tools."""
    return list(
        iter_document_pages(
            path,
            extension,
            engine=engine,
            dpi=dpi,
            max_pages=max_pages,
        )
    )


def image_size(image: np.ndarray) -> tuple[int, int]:
    """Return the (width, height) dimensions of an image array."""
    return int(image.shape[1]), int(image.shape[0])


def save_page_png(image: np.ndarray, path: Path, max_width: int | None = None) -> None:
    """Save a page array as PNG, optionally downscaled for a thumbnail."""
    mode = image_mode(image)
    pillow = Image.fromarray(image, mode=mode)
    if max_width and pillow.width > max_width:
        ratio = max_width / pillow.width
        pillow = pillow.resize(
            (max_width, max(1, int(pillow.height * ratio))),
            Image.Resampling.LANCZOS,
        )
    # Rendering previews must stay cheap on Render's 0.1 CPU. Pillow's
    # ``optimize=True`` asks zlib for maximum compression and can spend many
    # seconds on a single full-page image; a low compression level is several
    # times faster for almost the same file size.
    pillow.save(path, format="PNG", compress_level=3)
