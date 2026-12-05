"""
preprocessing.py - Document image preprocessing pipeline (no ML, OpenCV + NumPy only).

Step order (each step can be disabled in config.py):

    load (image) / render pages (PDF) -> [manual rotate] -> grayscale -> resolution normalization -> noise removal
         -> [sharpen] -> deskew -> contrast (CLAHE) -> binarization
         -> speckle removal -> save

Resolution is normalized early (right after grayscale) rather than last, so that
every later step (kernel sizes, block sizes) works on a predictable pixel scale,
and so we never resize a binary image, which would blur its hard edges.
"""

import logging
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import cv2
import numpy as np

from config import PreprocessingConfig
from image_utils import (ImageLoadError, ImageSaveError, ImageValidationError,
                         build_output_path, get_image_size, is_pdf, load_image,
                         render_pdf_pages, save_image, save_preview, to_gray)

logger = logging.getLogger(__name__)


# ======================================================================
# Result object
# ======================================================================
@dataclass
class PreprocessingResult:
    """What the pipeline returns for every image."""
    success: bool
    status: str                                   # "success" | "failed"
    input_path: str
    output_path: Optional[str] = None
    steps_applied: List[str] = field(default_factory=list)
    steps_skipped: List[str] = field(default_factory=list)
    original_size: Optional[Tuple[int, int]] = None   # (width, height)
    output_size: Optional[Tuple[int, int]] = None
    deskew_angle: float = 0.0                     # degrees of correction applied (+ = counter-clockwise)
    deskew_method: Optional[str] = None           # how the angle was found
    page_number: Optional[int] = None             # 1-based page for PDFs, None for images
    preview_path: Optional[str] = None            # display copy of the original (if requested)
    error: Optional[str] = None

    def to_dict(self) -> Dict:
        return asdict(self)


@dataclass
class DocumentResult:
    """Result for a whole file: one entry in `pages` for an image, one per page for a PDF."""
    success: bool                                 # True only if every page was processed
    status: str                                   # "success" | "partial" | "failed"
    input_path: str
    file_type: str = "image"                      # "image" | "pdf"
    page_count: int = 0                           # pages found in the file
    pages: List[PreprocessingResult] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error: Optional[str] = None                   # set when the file itself was unusable

    @property
    def output_paths(self) -> List[str]:
        return [pg.output_path for pg in self.pages if pg.output_path]

    def to_dict(self) -> Dict:
        return asdict(self)


# ======================================================================
# Individual steps - each is a pure function: image in, new image out
# ======================================================================
def normalize_resolution(gray: np.ndarray, cfg: PreprocessingConfig) -> np.ndarray:
    """Scale so the longest side ~= target_long_side, keeping the aspect ratio."""
    h, w = gray.shape[:2]
    scale = cfg.target_long_side / float(max(h, w))

    # Already close enough to the target - avoid pointless resampling.
    if abs(scale - 1.0) <= cfg.resize_tolerance:
        return gray
    scale = min(scale, cfg.max_upscale_factor)

    # Same scale factor for both axes => aspect ratio preserved.
    new_w, new_h = max(1, round(w * scale)), max(1, round(h * scale))
    # INTER_AREA is best for shrinking; INTER_CUBIC keeps strokes smooth when enlarging.
    interp = cv2.INTER_AREA if scale < 1.0 else cv2.INTER_CUBIC
    return cv2.resize(gray, (new_w, new_h), interpolation=interp)


def remove_noise(gray: np.ndarray, cfg: PreprocessingConfig) -> np.ndarray:
    """
    Median blur is the default: it removes salt-and-pepper speckles while keeping
    stroke edges sharp. A small 3x3 kernel avoids erasing thin characters.
    """
    k = cfg.denoise_kernel_size
    if cfg.denoise_method == "median":
        return cv2.medianBlur(gray, k)
    return cv2.GaussianBlur(gray, (k, k), cfg.gaussian_sigma)


def sharpen(gray: np.ndarray, cfg: PreprocessingConfig) -> np.ndarray:
    """Unsharp mask: original + amount * (original - blurred). Helps blurry scans."""
    blurred = cv2.GaussianBlur(gray, (0, 0), cfg.sharpen_sigma)
    return cv2.addWeighted(gray, 1.0 + cfg.sharpen_amount, blurred, -cfg.sharpen_amount, 0)


def rotate_90s(img: np.ndarray, clockwise_degrees: int) -> np.ndarray:
    """Lossless orientation fix for sideways / upside-down pages."""
    codes = {90: cv2.ROTATE_90_CLOCKWISE, 180: cv2.ROTATE_180,
             270: cv2.ROTATE_90_COUNTERCLOCKWISE}
    return cv2.rotate(img, codes[clockwise_degrees]) if clockwise_degrees in codes else img


def _rotate(img: np.ndarray, angle: float, fill: int, expand: bool = False) -> np.ndarray:
    """
    Rotate about the centre (positive = counter-clockwise).
    expand=True enlarges the canvas so no part of the rotated image is cut off;
    otherwise the canvas size is kept (used for fast detection searches).
    """
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), angle, 1.0)
    out_w, out_h = w, h
    if expand:
        cos, sin = abs(m[0, 0]), abs(m[0, 1])
        out_w, out_h = int(round(h * sin + w * cos)), int(round(h * cos + w * sin))
        m[0, 2] += out_w / 2.0 - w / 2.0     # shift so the image stays centred
        m[1, 2] += out_h / 2.0 - h / 2.0
    return cv2.warpAffine(img, m, (out_w, out_h), flags=cv2.INTER_CUBIC,
                          borderMode=cv2.BORDER_CONSTANT, borderValue=fill)


def _shrink(gray: np.ndarray, width: int) -> np.ndarray:
    """Downscale for fast detection (never upscales)."""
    h, w = gray.shape[:2]
    if w <= width:
        return gray
    s = width / float(w)
    return cv2.resize(gray, (width, max(1, int(h * s))), interpolation=cv2.INTER_AREA)


def _ink_map(small: np.ndarray) -> np.ndarray:
    """
    Binary "ink" map (white = ink/lines) that survives dark or unevenly lit photos.
    CLAHE evens out brightness first, then a *local* threshold finds dark strokes,
    unlike a single global Otsu threshold which fails on shadowed phone photos.
    """
    small = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8)).apply(small)
    small = cv2.GaussianBlur(small, (3, 3), 0)
    return cv2.adaptiveThreshold(small, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                 cv2.THRESH_BINARY_INV, 31, 10)


def estimate_skew_hough(gray: np.ndarray, cfg: PreprocessingConfig) -> Tuple[Optional[float], float]:
    """
    Find the dominant line direction using ruled lines, text baselines, table
    borders and page edges. Long lines vote for their angle (weighted by length).
    Angles are folded modulo 90, so vertical lines (margins, page sides) agree
    with horizontal ones.

    Returns (correction_angle, confidence). Confidence is the share of total line
    length that agrees with the winning direction (0..1); angle is None if no
    usable lines were found.
    """
    small = _shrink(gray, cfg.deskew_detect_width)
    small = cv2.GaussianBlur(cv2.createCLAHE(2.0, (8, 8)).apply(small), (5, 5), 0)
    edges = cv2.Canny(small, 40, 120)

    min_len = int(0.12 * min(small.shape[:2]))          # ignore short strokes
    lines = cv2.HoughLinesP(edges, 1, np.pi / 720, threshold=60,
                            minLineLength=min_len, maxLineGap=8)
    if lines is None:
        return None, 0.0
    segs = lines.reshape(-1, 4).astype(np.float64)
    dx, dy = segs[:, 2] - segs[:, 0], segs[:, 3] - segs[:, 1]

    # Direction of each line in degrees (counter-clockwise positive), folded to [-45, 45).
    angles = (np.degrees(np.arctan2(-dy, dx)) + 45.0) % 90.0 - 45.0
    weights = np.hypot(dx, dy)
    keep = np.abs(angles) <= cfg.deskew_max_angle
    if not keep.any():
        return None, 0.0
    angles, weights = angles[keep], weights[keep]

    # Histogram vote (1 degree bins, neighbours smoothed in), then average the
    # lines near the winning bin for a sub-degree estimate.
    hist, edges_ = np.histogram(angles, bins=np.arange(-45, 45.01, 1.0), weights=weights)
    smooth = hist + np.roll(hist, 1) + np.roll(hist, -1)
    peak = (edges_[smooth.argmax()] + edges_[smooth.argmax() + 1]) / 2.0
    near = np.abs(angles - peak) <= 2.0
    measured = float(np.average(angles[near], weights=weights[near]))
    confidence = float(weights[near].sum() / weights.sum())

    # `measured` is how the lines are tilted; the correction is the opposite turn.
    return -measured, confidence


def _projection_score(ink: np.ndarray, angle: float) -> float:
    """Variance of the row sums after rotating: highest when text rows are level."""
    rotated = _rotate(ink, angle, 0)
    return float(np.var(rotated.sum(axis=1, dtype=np.float64)))


def estimate_skew_projection(gray: np.ndarray, cfg: PreprocessingConfig,
                             around: Optional[float] = None, span: float = 1.5) -> float:
    """
    Projection-profile method. When text lines are horizontal, the row-sum
    histogram of ink is "spiky" (full rows alternate with empty gaps). Try many
    rotations and keep the one with the spikiest profile.

    around=None searches the full +/- deskew_max_angle range (coarse then fine);
    otherwise only a small window of +/- `span` degrees around that angle is
    searched, which is used to refine the Hough estimate.
    """
    ink = _ink_map(_shrink(gray, cfg.deskew_detect_width))
    if around is None:
        coarse = np.arange(-cfg.deskew_max_angle, cfg.deskew_max_angle + 0.01, 0.5)
        best = max(coarse, key=lambda a: _projection_score(ink, a))
        around, span = float(best), 0.5
    fine = np.arange(around - span, around + span + 0.01, 0.05)
    return float(max(fine, key=lambda a: _projection_score(ink, a)))


def estimate_skew_angle(gray: np.ndarray, cfg: PreprocessingConfig) -> float:
    """Correction angle (degrees, counter-clockwise positive) that straightens the page."""
    return detect_skew(gray, cfg)[0]


def detect_skew(gray: np.ndarray, cfg: PreprocessingConfig) -> Tuple[float, str]:
    """Return (correction_angle, method_used) following cfg.deskew_method."""
    if cfg.deskew_manual_angle is not None:
        return float(cfg.deskew_manual_angle), "manual"

    if cfg.deskew_method in ("auto", "hough"):
        angle, conf = estimate_skew_hough(gray, cfg)
        trusted = angle is not None and (cfg.deskew_method == "hough"
                                         or conf >= cfg.deskew_hough_min_confidence)
        if trusted:
            if cfg.deskew_method == "hough":
                return angle, "hough"
            # Refine: search a narrow window around the Hough angle. Only accept
            # the refinement if it stays close, otherwise trust the line vote.
            refined = estimate_skew_projection(gray, cfg, around=angle, span=1.5)
            return (refined if abs(refined - angle) <= 1.5 else angle), "hough+projection"

    return estimate_skew_projection(gray, cfg), "projection"


def deskew(gray: np.ndarray, cfg: PreprocessingConfig) -> Tuple[np.ndarray, float, str]:
    """Detect and correct tilt. Returns (image, correction_angle_applied, method)."""
    angle, method = detect_skew(gray, cfg)
    if abs(angle) < cfg.deskew_min_angle:
        return gray, 0.0, method  # essentially straight; do not resample
    out = _rotate(gray, angle, cfg.deskew_fill_value, expand=cfg.deskew_expand_canvas)
    return out, round(angle, 2), method


def enhance_contrast(gray: np.ndarray, cfg: PreprocessingConfig) -> np.ndarray:
    """CLAHE: contrast boost computed per tile, so faint areas improve without
    over-amplifying noise (clip limit caps the amplification)."""
    clahe = cv2.createCLAHE(clipLimit=cfg.clahe_clip_limit,
                            tileGridSize=tuple(cfg.clahe_tile_grid_size))
    return clahe.apply(gray)


def binarize(gray: np.ndarray, cfg: PreprocessingConfig) -> np.ndarray:
    """Black text on white background."""
    if cfg.threshold_method == "otsu":
        # One global threshold chosen automatically; good for evenly lit pages.
        # A light blur first stabilizes the histogram.
        blurred = cv2.GaussianBlur(gray, (5, 5), 0)
        _, out = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY | cv2.THRESH_OTSU)
        return out

    # Adaptive: a separate threshold per neighbourhood; handles shadows and
    # uneven lighting that defeat a single global threshold.
    method = (cv2.ADAPTIVE_THRESH_GAUSSIAN_C if cfg.adaptive_method == "gaussian"
              else cv2.ADAPTIVE_THRESH_MEAN_C)
    src = gray
    if cfg.pre_threshold_blur:
        # Smooth grain first so it is not mistaken for ink.
        k = cfg.pre_threshold_blur
        src = cv2.GaussianBlur(gray, (k, k), 0)
    return cv2.adaptiveThreshold(src, 255, method, cv2.THRESH_BINARY,
                                 cfg.adaptive_block_size, cfg.adaptive_c)


def remove_speckles(binary: np.ndarray, cfg: PreprocessingConfig) -> np.ndarray:
    """Erase tiny black blobs (leftover noise) using connected-component analysis.
    Real characters, punctuation and i-dots are far larger than min_speckle_area."""
    ink = cv2.bitwise_not(binary)                      # ink -> white for labelling
    n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
    # Label 0 is the background; keep only components at or above the size limit.
    keep = np.zeros(n, dtype=bool)
    keep[1:] = stats[1:, cv2.CC_STAT_AREA] >= cfg.min_speckle_area
    cleaned_ink = np.where(keep[labels], 255, 0).astype(np.uint8)
    return cv2.bitwise_not(cleaned_ink)


# ======================================================================
# Pipeline
# ======================================================================
class DocumentPreprocessor:
    """Reusable pipeline object. Create once, call process() per image."""

    def __init__(self, config: Optional[PreprocessingConfig] = None):
        self.config = config or PreprocessingConfig()
        self.config.validate()

    def process_array(self, image: np.ndarray) -> Tuple[np.ndarray, PreprocessingResult]:
        """Run the pipeline on an in-memory image (the input array is not modified)."""
        cfg = self.config
        result = PreprocessingResult(success=False, status="failed", input_path="<array>",
                                     original_size=get_image_size(image))

        def run(name: str, enabled: bool, fn, img):
            """Execute a step if enabled and record what happened."""
            if not enabled:
                result.steps_skipped.append(name)
                return img
            out = fn(img)
            result.steps_applied.append(name)
            return out

        # .copy() guarantees the caller's array is never touched.
        img = image.copy()
        # Manual 90/180/270 orientation fix happens first so detection sees an upright page.
        img = run("rotate", cfg.enable_rotation and cfg.manual_rotation != 0,
                  lambda i: rotate_90s(i, cfg.manual_rotation), img)
        img = run("grayscale", cfg.enable_grayscale, to_gray, img)
        img = run("resize", cfg.enable_resize, lambda i: normalize_resolution(i, cfg), img)
        img = run("denoise", cfg.enable_denoise, lambda i: remove_noise(i, cfg), img)
        img = run("sharpen", cfg.enable_sharpen, lambda i: sharpen(i, cfg), img)

        def _deskew(i):
            out, ang, method = deskew(i, cfg)
            result.deskew_angle, result.deskew_method = ang, method
            return out
        img = run("deskew", cfg.enable_deskew, _deskew, img)

        img = run("contrast", cfg.enable_contrast, lambda i: enhance_contrast(i, cfg), img)
        img = run("binarization", cfg.enable_binarization, lambda i: binarize(i, cfg), img)
        img = run("speckle_removal", cfg.enable_speckle_removal, lambda i: remove_speckles(i, cfg), img)

        result.output_size = get_image_size(img)
        result.success, result.status = True, "success"
        return img, result

    # ------------------------------------------------------------------
    # Shared helpers
    # ------------------------------------------------------------------
    def _run_and_save(self, original: np.ndarray, input_path, page: Optional[int] = None,
                      preview_dir=None) -> PreprocessingResult:
        """Process one in-memory image and write the result next to (never over) the source."""
        cfg = self.config
        processed, result = self.process_array(original)
        result.input_path, result.page_number = str(input_path), page

        out_path = build_output_path(input_path, cfg.output_dir, cfg.output_suffix,
                                     cfg.output_format, cfg.overwrite_existing_output, page=page)
        save_image(processed, out_path)
        result.output_path = str(out_path)

        if preview_dir is not None:                       # optional display copy of the input
            Path(preview_dir).mkdir(parents=True, exist_ok=True)
            result.preview_path = str(save_preview(original, Path(preview_dir) / f"{out_path.stem}_orig"))
        logger.info("Processed %s%s -> %s", input_path, f" p.{page}" if page else "", out_path)
        return result

    @staticmethod
    def _failure(input_path, exc: Exception, page: Optional[int] = None) -> PreprocessingResult:
        """Turn any exception into a failed result instead of crashing the caller."""
        if isinstance(exc, (ImageValidationError, ImageLoadError, ImageSaveError)):
            msg = str(exc)                                # expected, user-facing problems
            logger.warning("Preprocessing failed for %s: %s", input_path, msg)
        elif isinstance(exc, cv2.error):
            msg = f"OpenCV error: {exc}"
            logger.error(msg)
        else:
            msg = f"Unexpected error: {exc}"
            logger.exception("Unexpected failure for %s", input_path)
        return PreprocessingResult(success=False, status="failed", input_path=str(input_path),
                                   page_number=page, error=msg)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def process(self, input_path, preview_dir=None) -> PreprocessingResult:
        """Image files only (JPG/PNG/TIFF). Never raises; failures are reported in the result.
        For PDFs, or when you are unsure of the type, use process_file()."""
        try:
            original = load_image(input_path)             # file on disk stays untouched
            return self._run_and_save(original, input_path, None, preview_dir)
        except Exception as exc:
            return self._failure(input_path, exc)

    def process_file(self, input_path, preview_dir=None) -> DocumentResult:
        """
        Main entry point: accepts images AND PDFs and always returns a DocumentResult.
        Each PDF page is rendered at cfg.pdf_dpi and run through the same pipeline.
        One bad page does not stop the others (status becomes "partial").
        """
        cfg = self.config
        doc = DocumentResult(success=False, status="failed", input_path=str(input_path),
                             file_type="pdf" if is_pdf(input_path) else "image")

        if doc.file_type == "image":
            page_result = self.process(input_path, preview_dir)
            doc.page_count = 1
            doc.pages = [page_result]
            doc.error = page_result.error
        else:
            try:
                for number, total, image, err in render_pdf_pages(
                        input_path, cfg.pdf_dpi, cfg.pdf_max_pages, cfg.pdf_max_side_pixels):
                    doc.page_count = total
                    if image is None:                     # this page could not be rendered
                        doc.pages.append(PreprocessingResult(
                            success=False, status="failed", input_path=str(input_path),
                            page_number=number, error=err))
                        continue
                    try:
                        doc.pages.append(self._run_and_save(image, input_path, number, preview_dir))
                    except Exception as exc:
                        doc.pages.append(self._failure(input_path, exc, number))
                    del image                             # free memory before the next page
                if doc.page_count > cfg.pdf_max_pages:
                    doc.warnings.append(f"PDF has {doc.page_count} pages; only the first "
                                        f"{cfg.pdf_max_pages} were processed.")
            except Exception as exc:                      # file-level problem (corrupt, encrypted...)
                doc.error = self._failure(input_path, exc).error

        ok = sum(pg.success for pg in doc.pages)
        if doc.pages and ok == len(doc.pages) and not doc.error:
            doc.success, doc.status = True, "success"
        elif ok:
            doc.status = "partial"
            doc.warnings.append(f"{len(doc.pages) - ok} page(s) failed.")
        return doc


def preprocess_image(input_path, config: Optional[PreprocessingConfig] = None) -> PreprocessingResult:
    """Convenience one-liner for a single image file."""
    return DocumentPreprocessor(config).process(input_path)


def preprocess_document(input_path, config: Optional[PreprocessingConfig] = None) -> DocumentResult:
    """Convenience one-liner for images or PDFs (multi-page aware)."""
    return DocumentPreprocessor(config).process_file(input_path)
