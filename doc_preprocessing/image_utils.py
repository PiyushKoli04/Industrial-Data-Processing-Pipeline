"""
image_utils.py - Loading, validation, saving and small helpers.

Nothing here modifies the source file on disk. Images are read into memory
and every later step works on copies.
"""

from pathlib import Path
from typing import Iterator, Optional, Tuple, Union

import cv2
import numpy as np

from config import MAX_FILE_SIZE_MB, PDF_EXTENSIONS, SUPPORTED_EXTENSIONS

PathLike = Union[str, Path]


# ----------------------------------------------------------------------
# Custom exceptions - let callers distinguish failure causes
# ----------------------------------------------------------------------
class ImageValidationError(Exception):
    """File is missing, empty, too large, or has an unsupported format."""


class ImageLoadError(Exception):
    """File passed validation but could not be decoded as an image."""


class ImageSaveError(Exception):
    """Processed image could not be written to disk."""


# ----------------------------------------------------------------------
# Validation and loading
# ----------------------------------------------------------------------
def validate_image_path(path: PathLike) -> Path:
    """Check that `path` points to a readable, supported image file."""
    p = Path(path)
    if not p.exists():
        raise ImageValidationError(f"File not found: {p}")
    if not p.is_file():
        raise ImageValidationError(f"Not a file: {p}")
    if p.suffix.lower() in PDF_EXTENSIONS:
        raise ImageValidationError(
            "PDF files must be processed with DocumentPreprocessor.process_file()")
    if p.suffix.lower() not in SUPPORTED_EXTENSIONS:
        raise ImageValidationError(
            f"Unsupported format '{p.suffix}'. Supported: {', '.join(SUPPORTED_EXTENSIONS)}"
        )
    size = p.stat().st_size
    if size == 0:
        raise ImageValidationError(f"File is empty: {p}")
    if size > MAX_FILE_SIZE_MB * 1024 * 1024:
        raise ImageValidationError(f"File exceeds {MAX_FILE_SIZE_MB} MB limit: {p}")
    return p


def load_image(path: PathLike) -> np.ndarray:
    """
    Validate and load an image as an 8-bit BGR or grayscale array.

    The file is only *read*; the returned array is a fresh in-memory copy.
    np.fromfile + cv2.imdecode is used instead of cv2.imread because imread
    fails on paths with non-ASCII characters on some platforms.
    """
    p = validate_image_path(path)
    try:
        data = np.fromfile(str(p), dtype=np.uint8)
        # IMREAD_UNCHANGED keeps alpha / 16-bit data so we can handle it explicitly.
        img = cv2.imdecode(data, cv2.IMREAD_UNCHANGED)
    except Exception as exc:  # I/O problems, permission errors, ...
        raise ImageLoadError(f"Could not read {p}: {exc}") from exc

    # The extension looked fine but the content is corrupt / not an image.
    if img is None or img.size == 0:
        raise ImageLoadError(f"File is corrupted or not a valid image: {p}")

    return _normalize_to_8bit_bgr_or_gray(img)


def _normalize_to_8bit_bgr_or_gray(img: np.ndarray) -> np.ndarray:
    """Convert 16-bit and alpha-channel images into plain 8-bit images."""
    # 16-bit TIFFs: scale to 0-255.
    if img.dtype != np.uint8:
        img = cv2.normalize(img, None, 0, 255, cv2.NORM_MINMAX).astype(np.uint8)

    # BGRA -> BGR, compositing transparent pixels onto white paper.
    if img.ndim == 3 and img.shape[2] == 4:
        alpha = img[:, :, 3:4].astype(np.float32) / 255.0
        bgr = img[:, :, :3].astype(np.float32)
        img = (bgr * alpha + 255.0 * (1.0 - alpha)).astype(np.uint8)

    # Gray + alpha (2 channels) -> keep gray only.
    if img.ndim == 3 and img.shape[2] == 2:
        img = img[:, :, 0]

    return img


# ----------------------------------------------------------------------
# PDF input
# ----------------------------------------------------------------------
def is_pdf(path: PathLike) -> bool:
    return Path(path).suffix.lower() in PDF_EXTENSIONS


def validate_pdf_path(path: PathLike) -> Path:
    """Check existence, size and the '%PDF' signature (not just the extension)."""
    p = Path(path)
    if not p.exists():
        raise ImageValidationError(f"File not found: {p}")
    if not p.is_file():
        raise ImageValidationError(f"Not a file: {p}")
    size = p.stat().st_size
    if size == 0:
        raise ImageValidationError(f"File is empty: {p}")
    if size > MAX_FILE_SIZE_MB * 1024 * 1024:
        raise ImageValidationError(f"File exceeds {MAX_FILE_SIZE_MB} MB limit: {p}")
    with open(p, "rb") as fh:
        if b"%PDF" not in fh.read(1024):      # spec allows a little junk before the header
            raise ImageValidationError(f"Not a valid PDF (missing %PDF header): {p}")
    return p


def render_pdf_pages(path: PathLike, dpi: int = 300, max_pages: int = 50,
                     max_side_px: int = 6000
                     ) -> Iterator[Tuple[int, int, Optional[np.ndarray], Optional[str]]]:
    """
    Render a PDF one page at a time (pages are never all held in memory).

    Yields (page_number, total_pages, image, error). Page numbers start at 1.
    `image` is an 8-bit BGR array; if one page fails to render, `image` is None and
    `error` explains why, so the remaining pages can still be processed.
    Raises ImageValidationError / ImageLoadError if the file itself is unusable
    (missing, not a PDF, password-protected, corrupt, zero pages).

    The PDF is only read, never modified. pypdfium2 is imported lazily so that
    image-only users do not need it installed.
    """
    p = validate_pdf_path(path)
    try:
        import pypdfium2 as pdfium
    except ImportError as exc:
        raise ImageLoadError("PDF support needs the 'pypdfium2' package "
                             "(pip install pypdfium2)") from exc

    try:
        # Loading from bytes (not a path string) also works with non-ASCII file names.
        pdf = pdfium.PdfDocument(np.fromfile(str(p), dtype=np.uint8).tobytes())
    except Exception as exc:
        msg = str(exc).lower()
        if "password" in msg:
            raise ImageLoadError(f"PDF is password-protected: {p.name}") from exc
        raise ImageLoadError(f"PDF is corrupted or unreadable: {p.name}") from exc

    try:
        total = len(pdf)
        if total == 0:
            raise ImageLoadError(f"PDF has no pages: {p.name}")

        for index in range(min(total, max_pages)):
            page = None
            try:
                page = pdf[index]
                width_pt, height_pt = page.get_size()          # page size in points (1/72 inch)
                scale = dpi / 72.0
                # Cap the pixel size so a huge poster page cannot exhaust memory.
                scale = min(scale, max_side_px / max(width_pt, height_pt))
                bitmap = page.render(scale=scale)             # white background, BGR
                img = _normalize_to_8bit_bgr_or_gray(bitmap.to_numpy().copy())
                yield index + 1, total, img, None
            except Exception as exc:
                yield index + 1, total, None, f"Could not render page {index + 1}: {exc}"
            finally:
                if page is not None:
                    page.close()
    finally:
        pdf.close()


# ----------------------------------------------------------------------
# Small helpers
# ----------------------------------------------------------------------
def get_image_size(img: np.ndarray) -> Tuple[int, int]:
    """Return (width, height)."""
    h, w = img.shape[:2]
    return w, h


def is_grayscale(img: np.ndarray) -> bool:
    return img.ndim == 2 or (img.ndim == 3 and img.shape[2] == 1)


def to_gray(img: np.ndarray) -> np.ndarray:
    """Convert to single-channel grayscale (returns a copy if already gray)."""
    if is_grayscale(img):
        return img.reshape(img.shape[:2]).copy()
    return cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)


# ----------------------------------------------------------------------
# Output
# ----------------------------------------------------------------------
def build_output_path(input_path: PathLike, output_dir: PathLike, suffix: str,
                      extension: str, overwrite: bool = False,
                      page: Optional[int] = None) -> Path:
    """
    Build a destination path that can never equal the original file.

    Example: scans/invoice.jpg -> output/invoice_processed.png
    If that exists and overwrite=False, invoice_processed_1.png, _2, ... is used.
    PDF pages add a page tag: report.pdf, page 3 -> output/report_page003_processed.png
    """
    src = Path(input_path).resolve()
    out_dir = Path(output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    stem = src.stem if page is None else f"{src.stem}_page{page:03d}"
    candidate = out_dir / f"{stem}{suffix}{extension}"
    if not overwrite:
        counter = 1
        while candidate.exists():
            candidate = out_dir / f"{stem}{suffix}_{counter}{extension}"
            counter += 1

    # Last-resort safety net: refuse to write onto the source file.
    if candidate.resolve() == src:
        raise ImageSaveError("Output path would overwrite the original image")
    return candidate


def save_image(img: np.ndarray, out_path: PathLike) -> Path:
    """Encode and write the image (cv2.imencode handles non-ASCII paths)."""
    out_path = Path(out_path)
    try:
        ok, buf = cv2.imencode(out_path.suffix, img)
        if not ok:
            raise ImageSaveError(f"OpenCV could not encode as '{out_path.suffix}'")
        buf.tofile(str(out_path))
    except ImageSaveError:
        raise
    except Exception as exc:
        raise ImageSaveError(f"Could not write {out_path}: {exc}") from exc
    return out_path


def save_preview(img: np.ndarray, out_path: PathLike, max_side: int = 2000) -> Path:
    """Save a (possibly downscaled) PNG copy for on-screen display, e.g. in the web UI.
    This is a display copy only; the original file is never altered."""
    h, w = img.shape[:2]
    if max(h, w) > max_side:
        s = max_side / float(max(h, w))
        img = cv2.resize(img, (max(1, int(w * s)), max(1, int(h * s))), interpolation=cv2.INTER_AREA)
    return save_image(img, Path(out_path).with_suffix(".png"))
