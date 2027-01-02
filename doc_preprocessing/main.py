"""
main.py - Simple entry point for the preprocessing module.

Usage:
    python main.py scan1.jpg scan2.png                  # process specific files
    python main.py report.pdf --dpi 300                 # PDFs: every page is processed
    python main.py scan.tif --threshold otsu            # use Otsu instead of adaptive
    python main.py scan.jpg --output-dir cleaned --sharpen
"""

import argparse
import json
import logging
import sys
from pathlib import Path

from config import PreprocessingConfig
from preprocessing import DocumentPreprocessor


def parse_args():
    p = argparse.ArgumentParser(description="Preprocess document images for OCR.")
    p.add_argument("images", nargs="+", help="Input files (JPG, JPEG, PNG, TIFF, PDF)")
    p.add_argument("--output-dir", default="output", help="Where processed images are saved")
    p.add_argument("--dpi", type=int, default=300, help="Render resolution for PDF pages")
    p.add_argument("--max-pages", type=int, default=50, help="Maximum PDF pages to process")
    p.add_argument("--threshold", choices=["adaptive", "otsu"], default="adaptive")
    p.add_argument("--denoise", choices=["median", "gaussian"], default="median")
    p.add_argument("--sharpen", action="store_true", help="Enable unsharp mask (blurry scans)")
    p.add_argument("--no-deskew", action="store_true")
    p.add_argument("--no-contrast", action="store_true")
    p.add_argument("--no-binarize", action="store_true", help="Keep grayscale output")
    return p.parse_args()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    args = parse_args()

    cfg = PreprocessingConfig(
        output_dir=Path(args.output_dir),
        pdf_dpi=args.dpi,
        pdf_max_pages=args.max_pages,
        threshold_method=args.threshold,
        denoise_method=args.denoise,
        enable_sharpen=args.sharpen,
        enable_deskew=not args.no_deskew,
        enable_contrast=not args.no_contrast,
        enable_binarization=not args.no_binarize,
        enable_speckle_removal=not args.no_binarize,
    )
    pipeline = DocumentPreprocessor(cfg)

    failures = 0
    for path in args.images:
        result = pipeline.process_file(path)     # handles images and PDFs
        print(json.dumps(result.to_dict(), indent=2))
        failures += result.status == "failed"
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
