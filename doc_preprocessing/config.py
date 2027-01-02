"""
config.py - Central settings for the document preprocessing module.

Every pipeline step can be switched on/off here (or by building a custom
PreprocessingConfig at runtime), and every tunable number lives in one place.
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional, Tuple

# File formats the loader accepts (compared case-insensitively).
SUPPORTED_EXTENSIONS: Tuple[str, ...] = (".jpg", ".jpeg", ".png", ".tif", ".tiff")

# PDFs are accepted too: each page is rendered to an image, then preprocessed.
PDF_EXTENSIONS: Tuple[str, ...] = (".pdf",)
SUPPORTED_DOCUMENT_EXTENSIONS: Tuple[str, ...] = SUPPORTED_EXTENSIONS + PDF_EXTENSIONS

# Reject absurdly large files before trying to decode them (protects memory).
MAX_FILE_SIZE_MB = 100


@dataclass
class PreprocessingConfig:
    # ------------------------------------------------------------------
    # Step toggles (the pipeline runs enabled steps in a fixed order)
    # ------------------------------------------------------------------
    enable_grayscale: bool = True
    enable_rotation: bool = True      # applies manual_rotation below (no-op when it is 0)
    enable_resize: bool = True
    enable_denoise: bool = True
    enable_sharpen: bool = False      # optional; helps blurry scans, off by default
    enable_deskew: bool = True
    enable_contrast: bool = True
    enable_binarization: bool = True
    enable_speckle_removal: bool = True   # cleans leftover dots after binarization

    # ------------------------------------------------------------------
    # PDF input (each page is rendered to an image before preprocessing)
    # ------------------------------------------------------------------
    pdf_dpi: int = 300                # render resolution; 300 is the usual OCR standard
    pdf_max_pages: int = 50           # pages beyond this are skipped (with a warning)
    pdf_max_side_pixels: int = 6000   # safety cap so poster-sized pages cannot exhaust memory

    # ------------------------------------------------------------------
    # Manual orientation fix (for pages scanned sideways / upside down).
    # Lossless 90-degree turns, applied before everything else.
    # ------------------------------------------------------------------
    manual_rotation: int = 0          # clockwise degrees: 0, 90, 180 or 270

    # ------------------------------------------------------------------
    # Resolution normalization
    # ------------------------------------------------------------------
    # Longest side is scaled to this many pixels (A4 at 300 DPI ~ 3508 px).
    target_long_side: int = 3000
    # Never upscale by more than this factor (huge upscales just invent blur).
    max_upscale_factor: float = 3.0
    # Skip resizing if the image is already within +/- this fraction of target.
    resize_tolerance: float = 0.10

    # ------------------------------------------------------------------
    # Noise removal
    # ------------------------------------------------------------------
    denoise_method: str = "median"    # "median" or "gaussian"
    denoise_kernel_size: int = 3      # must be odd; 3 keeps thin strokes intact
    gaussian_sigma: float = 0.0       # 0 => OpenCV derives sigma from kernel size

    # ------------------------------------------------------------------
    # Optional sharpening (unsharp mask)
    # ------------------------------------------------------------------
    sharpen_amount: float = 1.0       # strength of the unsharp mask
    sharpen_sigma: float = 2.0        # blur radius used to build the mask

    # ------------------------------------------------------------------
    # Deskewing
    # ------------------------------------------------------------------
    # "auto"       = ruled lines / text baselines (Hough), refined and backed up by
    #                a projection-profile search. Best general choice.
    # "hough"      = line detection only.
    # "projection" = projection profile only (good for plain text without lines).
    deskew_method: str = "auto"
    deskew_max_angle: float = 45.0    # search range: -45 .. +45 degrees
    deskew_min_angle: float = 0.2     # ignore tiny angles (avoids needless resampling)
    deskew_detect_width: int = 900    # image is shrunk to this width for fast detection
    deskew_fill_value: int = 255      # colour of corners exposed by rotation (white)
    deskew_expand_canvas: bool = True # grow the canvas so rotated corners are not cut off
    # Minimum share of line length that must agree for the Hough result to be trusted.
    deskew_hough_min_confidence: float = 0.30
    # None = detect automatically. A number (degrees, positive = counter-clockwise)
    # forces that exact correction instead of detecting one.
    deskew_manual_angle: Optional[float] = None

    # ------------------------------------------------------------------
    # Contrast enhancement (CLAHE)
    # ------------------------------------------------------------------
    clahe_clip_limit: float = 2.0
    clahe_tile_grid_size: Tuple[int, int] = (8, 8)

    # ------------------------------------------------------------------
    # Binarization
    # ------------------------------------------------------------------
    threshold_method: str = "adaptive"  # "adaptive" or "otsu"
    adaptive_block_size: int = 41       # odd; neighbourhood used per-pixel
    adaptive_c: int = 15                # constant subtracted from the local mean
    adaptive_method: str = "gaussian"   # "gaussian" or "mean"
    # Light blur applied only to the thresholding input; stops adaptive
    # thresholding from turning residual grain into black dots (0 = off).
    pre_threshold_blur: int = 5

    # ------------------------------------------------------------------
    # Speckle removal (after binarization)
    # ------------------------------------------------------------------
    # Black blobs smaller than this many pixels are erased. Chosen below the
    # area of a full stop / i-dot at the default 3000 px resolution (~50+ px).
    min_speckle_area: int = 30

    # ------------------------------------------------------------------
    # Output
    # ------------------------------------------------------------------
    output_dir: Path = field(default_factory=lambda: Path("output"))
    output_suffix: str = "_processed"
    output_format: str = ".png"         # lossless, so no new artefacts are added
    overwrite_existing_output: bool = False  # False => adds _1, _2... (never touches the original)

    def validate(self) -> None:
        """Raise ValueError for settings that would crash OpenCV later."""
        if self.denoise_method not in ("median", "gaussian"):
            raise ValueError("denoise_method must be 'median' or 'gaussian'")
        if self.denoise_kernel_size < 1 or self.denoise_kernel_size % 2 == 0:
            raise ValueError("denoise_kernel_size must be a positive odd integer")
        if self.threshold_method not in ("adaptive", "otsu"):
            raise ValueError("threshold_method must be 'adaptive' or 'otsu'")
        if self.adaptive_method not in ("gaussian", "mean"):
            raise ValueError("adaptive_method must be 'gaussian' or 'mean'")
        if self.adaptive_block_size < 3 or self.adaptive_block_size % 2 == 0:
            raise ValueError("adaptive_block_size must be an odd integer >= 3")
        if self.pre_threshold_blur and (self.pre_threshold_blur < 3 or self.pre_threshold_blur % 2 == 0):
            raise ValueError("pre_threshold_blur must be 0 (off) or an odd integer >= 3")
        if self.enable_speckle_removal and not self.enable_binarization:
            raise ValueError("enable_speckle_removal requires enable_binarization")
        if not 72 <= self.pdf_dpi <= 600:
            raise ValueError("pdf_dpi must be between 72 and 600")
        if self.pdf_max_pages < 1:
            raise ValueError("pdf_max_pages must be at least 1")
        if self.manual_rotation not in (0, 90, 180, 270):
            raise ValueError("manual_rotation must be 0, 90, 180 or 270")
        if self.deskew_method not in ("auto", "hough", "projection"):
            raise ValueError("deskew_method must be 'auto', 'hough' or 'projection'")
        if not 1 <= self.deskew_max_angle <= 45:
            raise ValueError("deskew_max_angle must be between 1 and 45")
        if self.deskew_manual_angle is not None and abs(self.deskew_manual_angle) > 180:
            raise ValueError("deskew_manual_angle must be between -180 and 180")
        if self.target_long_side < 200:
            raise ValueError("target_long_side is unreasonably small")
        if self.clahe_clip_limit <= 0:
            raise ValueError("clahe_clip_limit must be > 0")
        if not self.output_format.startswith("."):
            raise ValueError("output_format must start with '.', e.g. '.png'")
        # Later steps (deskew/contrast/threshold) need a single-channel image.
        needs_gray = (self.enable_denoise or self.enable_deskew or self.enable_contrast
                      or self.enable_binarization or self.enable_sharpen)
        if needs_gray and not self.enable_grayscale:
            raise ValueError("enable_grayscale must be True when denoise, sharpen, deskew, "
                             "contrast or binarization is enabled")


# Ready-made default instance used by main.py.
DEFAULT_CONFIG = PreprocessingConfig()
