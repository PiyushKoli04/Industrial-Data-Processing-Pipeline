"""Render local page previews for uploaded documents.

The offline pipeline writes previews while it runs OCR. Connected-mode jobs
only return the ``DocumentResult`` contract, so this helper renders previews
from the locally stored upload after the remote result arrives. It never runs
OCR and never changes the result contract.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps, ImageSequence, UnidentifiedImageError

try:
    import pymupdf as fitz
except ImportError:  # pragma: no cover - older PyMuPDF
    import fitz  # type: ignore[no-redef]

from services.ingestion import (
    ALLOWED_IMAGE_FORMATS,
    IngestionError,
    _image_to_array,
    _normalise_extension,
    save_page_png,
)

logger = logging.getLogger(__name__)

THUMB_WIDTH = 480


def _pdf_previews(path: Path, dpi: int, max_pages: int) -> Iterator[tuple[int, np.ndarray]]:
    """Yield RGB numpy arrays for pages rendered from a PDF file."""
    try:
        document = fitz.open(path)
    except Exception as exc:
        raise IngestionError("The PDF could not be opened for previews.") from exc

    try:
        if document.needs_pass:
            raise IngestionError("The PDF is password protected.")
        zoom = max(0.5, float(dpi) / 72.0)
        for page_number, page in enumerate(document, start=1):
            if page_number > max_pages:
                break
            if page.rotation:
                page.set_rotation(0)
            pixmap = page.get_pixmap(
                matrix=fitz.Matrix(zoom, zoom),
                alpha=False,
                colorspace=fitz.csRGB,
            )
            rgb = np.frombuffer(
                pixmap.samples, dtype=np.uint8
            ).reshape(pixmap.height, pixmap.width, pixmap.n)
            if pixmap.n == 4:
                rgb = rgb[:, :, :3]
            elif pixmap.n == 1:
                rgb = np.repeat(rgb, 3, axis=2)
            yield page_number, rgb
    finally:
        document.close()


def _image_previews(path: Path, max_pages: int) -> Iterator[tuple[int, np.ndarray]]:
    """Yield EXIF-transposed numpy arrays for frames in an image file."""
    try:
        image = Image.open(path)
    except (UnidentifiedImageError, OSError) as exc:
        raise IngestionError("The image could not be opened for previews.") from exc

    try:
        for page_number, frame in enumerate(ImageSequence.Iterator(image), start=1):
            if page_number > max_pages:
                break
            working = ImageOps.exif_transpose(frame)
            yield page_number, _image_to_array(working)
    finally:
        image.close()


def write_page_previews(
    source_path: Path,
    extension: str,
    pages_dir: Path,
    *,
    dpi: int = 300,
    max_pages: int = 100,
) -> list[Path]:
    """Render page PNGs and thumbnails from a stored upload."""

    source = Path(source_path)
    if not source.is_file():
        raise IngestionError("The stored upload could not be found.")
    normalized = _normalise_extension(extension)
    max_pages = max(1, int(max_pages))
    if normalized == "pdf":
        pages = _pdf_previews(source, dpi, max_pages)
    elif normalized in ALLOWED_IMAGE_FORMATS:
        pages = _image_previews(source, max_pages)
    else:
        raise IngestionError("Unsupported file type for previews.")

    target = Path(pages_dir)
    target.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for page_number, image in pages:
        image_path = target / f"page-{page_number:03d}.png"
        thumb_path = target / f"page-{page_number:03d}-thumb.png"
        save_page_png(image, image_path)
        save_page_png(image, thumb_path, max_width=THUMB_WIDTH)
        written.extend((image_path, thumb_path))
    return written
