from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np


@dataclass
class PreprocessedPage:
    """A deskewed/denoised working image plus the binary copy used for OCR."""

    working: np.ndarray
    ocr_image: np.ndarray
    skew_angle: float
    steps: list[str] = field(default_factory=list)

    @property
    def width(self) -> int:
        """Return the width of the working image in pixels."""
        return int(self.working.shape[1])

    @property
    def height(self) -> int:
        """Return the height of the working image in pixels."""
        return int(self.working.shape[0])


def _to_gray(image: np.ndarray) -> np.ndarray:
    """Convert a color image to grayscale if needed."""
    if image.ndim == 2:
        return image
    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2GRAY)
    return cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)


def detect_skew_angle(image: np.ndarray, max_angle: float = 12.0) -> float:
    """Estimate page skew from near-horizontal and near-vertical Hough lines.

    The function deliberately only considers small angles. Full-page photographs
    of documents should not be rotated by 90 degrees just because a table edge
    happens to dominate the line detector.
    """
    gray = _to_gray(image)
    height, width = gray.shape[:2]
    if height < 40 or width < 40:
        return 0.0

    # Work on a reduced copy: line detection is faster and less sensitive to
    # individual glyph edges.
    longest = max(height, width)
    scale = min(1.0, 1600.0 / longest)
    if scale < 1.0:
        sample = cv2.resize(
            gray,
            (max(1, int(width * scale)), max(1, int(height * scale))),
            interpolation=cv2.INTER_AREA,
        )
    else:
        sample = gray

    blurred = cv2.GaussianBlur(sample, (3, 3), 0)
    edges = cv2.Canny(blurred, 60, 180)
    min_line = max(40, int(min(edges.shape[:2]) * 0.12))
    lines = cv2.HoughLinesP(
        edges,
        1,
        np.pi / 180.0,
        threshold=70,
        minLineLength=min_line,
        maxLineGap=12,
    )
    if lines is None:
        return 0.0

    angles: list[float] = []
    for line in np.asarray(lines).reshape(-1, 4):
        x1, y1, x2, y2 = (float(value) for value in line)
        if x1 == x2 and y1 == y2:
            continue
        angle = float(np.degrees(np.arctan2(y2 - y1, x2 - x1)))
        # Fold the 180-degree ambiguity of a line, but ignore near-vertical
        # table borders: only text baselines and rules should drive deskew.
        if angle > 90.0:
            angle -= 180.0
        elif angle < -90.0:
            angle += 180.0
        if abs(angle) <= max_angle:
            angles.append(angle)

    if len(angles) < 3:
        return 0.0

    angle = float(np.median(angles))
    if abs(angle) < 0.15:
        return 0.0
    return round(angle, 3)


def rotate_image(image: np.ndarray, angle: float) -> np.ndarray:
    """Rotate around the centre while keeping the original canvas size."""
    if abs(angle) < 0.05:
        return image.copy()

    height, width = image.shape[:2]
    matrix = cv2.getRotationMatrix2D((width / 2.0, height / 2.0), angle, 1.0)
    border = 255 if image.ndim == 2 else (255, 255, 255)
    return cv2.warpAffine(
        image,
        matrix,
        (width, height),
        flags=cv2.INTER_LINEAR,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=border,
    )


def denoise_image(image: np.ndarray) -> np.ndarray:
    """Remove scanner speckle while preserving glyph edges."""
    return cv2.medianBlur(image, 3)


def adaptive_threshold(image: np.ndarray) -> np.ndarray:
    """Build the high-contrast grayscale copy handed to the OCR engine."""
    gray = _to_gray(image)
    return cv2.adaptiveThreshold(
        gray,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        31,
        15,
    )


def preprocess_page(image: np.ndarray) -> PreprocessedPage:
    """Deskew and denoise for display; threshold a copy for OCR.

    ``working`` keeps the page looking like a document. ``ocr_image`` is the
    binary version used by Tesseract. Both have exactly the same dimensions, so
    word boxes need no coordinate conversion.
    """
    angle = detect_skew_angle(image)
    working = rotate_image(image, -angle) if angle else image.copy()
    working = denoise_image(working)
    ocr_image = adaptive_threshold(working)

    steps = ["deskew", "denoise", "adaptive-threshold"]
    return PreprocessedPage(
        working=working,
        ocr_image=ocr_image,
        skew_angle=abs(angle),
        steps=steps,
    )


def image_to_rgb(image: np.ndarray) -> np.ndarray:
    """Convert an OpenCV image to RGB for Pillow without copying when possible."""
    if image.ndim == 2:
        return image
    if image.shape[2] == 4:
        return cv2.cvtColor(image, cv2.COLOR_BGRA2RGB)
    return cv2.cvtColor(image, cv2.COLOR_BGR2RGB)


def image_mode(image: np.ndarray) -> str:
    """Return the Pillow mode string for an OpenCV image array."""
    return "L" if image.ndim == 2 else "RGB"


def summarize_steps(page: PreprocessedPage) -> dict[str, Any]:
    """Return a summary dictionary of preprocessing metadata for a page."""
    return {
        "skew_angle": round(page.skew_angle, 3),
        "steps": list(page.steps),
        "width": page.width,
        "height": page.height,
    }
