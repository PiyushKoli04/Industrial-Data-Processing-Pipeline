"""Run every synthetic fixture through ingestion and validate the result contract.

Usage:
    python scripts/benchmark_fixtures.py

This exercises validation, page rendering, text-layer detection/OCR and builds a
DocumentResult for each fixture. It prints per-file page counts, engines,
confidence and timings, and exits non-zero if any fixture fails validation.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import load_settings  # noqa: E402
from schemas import DocumentResult, PageResult, Word  # noqa: E402
from scripts.make_fixtures import build_fixtures  # noqa: E402
from services.ingestion import ingest_document, validate_document_file  # noqa: E402
from services.ocr import find_tesseract, get_engine  # noqa: E402


def run() -> int:
    settings = load_settings()
    binary = find_tesseract(settings.tesseract_cmd)
    engine = get_engine(
        {
            "TESSERACT_CMD": str(binary) if binary else "",
            "OCR_LANGUAGE": settings.ocr_language,
            "OCR_TIMEOUT": settings.ocr_timeout,
        }
    )
    if engine is None:
        print("ERROR: Tesseract is required for the scanned fixtures.")
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        fixture_dir = Path(tmp) / "fixtures"
        fixtures = build_fixtures(fixture_dir)
        failures = 0
        print(f"Processing {len(fixtures)} fixtures with {binary}\n")

        for item in fixtures:
            path = Path(item["path"])
            extension = path.suffix.lower().lstrip(".")
            started = time.perf_counter()
            try:
                validate_document_file(
                    path, extension, 50 * 1024 * 1024, max_pages=100
                )
                pages = ingest_document(
                    path,
                    extension,
                    engine=engine,
                    dpi=settings.ocr_dpi,
                    max_pages=settings.max_pages,
                )
                result = DocumentResult(
                    job_id=f"fixture-{path.stem}"[:32],
                    file_name=path.name,
                    pages=[
                        PageResult(
                            page_number=page.page_number,
                            width=page.width,
                            height=page.height,
                            text=page.text,
                            words=[Word(**word) for word in page.words],
                        )
                        for page in pages
                    ],
                    review_required=True,
                )
                reloaded = DocumentResult.model_validate(result.model_dump(mode="json"))
                elapsed = time.perf_counter() - started
                engines = ",".join(sorted({page.engine for page in pages}))
                confidence = (
                    sum(page.confidence for page in pages) / len(pages) if pages else 0
                )
                words = sum(len(page.words) for page in pages)
                print(
                    f"  [OK  ] {path.name:<30} "
                    f"{len(reloaded.pages)} page(s)  {engines:<13} "
                    f"{words:>4} words  {confidence:0.3f} conf  {elapsed:5.2f}s"
                )
                if not pages or not any(page.text.strip() for page in pages):
                    print("         WARNING: no text was extracted.")
                    failures += 1
            except Exception as exc:  # noqa: BLE001 - benchmark harness
                failures += 1
                print(f"  [FAIL] {path.name:<30} {type(exc).__name__}: {exc}")

        print()
        if failures:
            print(f"{failures} fixture(s) failed.")
            return 1
        print(f"All {len(fixtures)} fixtures produced a valid DocumentResult.")
        return 0


if __name__ == "__main__":
    raise SystemExit(run())
