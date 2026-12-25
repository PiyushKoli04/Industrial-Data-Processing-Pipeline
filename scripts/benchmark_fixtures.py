"""Run every synthetic fixture through ingestion, extraction and XLSX export.

Usage:
    python scripts/benchmark_fixtures.py

This exercises validation, page rendering, text-layer detection/OCR, field and
table extraction, schema suggestion, type validation and workbook generation for
every fixture. It prints per-file page counts, engines, extraction counts,
confidence, warnings and timings, and exits non-zero if any fixture fails.
"""

from __future__ import annotations

import sys
import tempfile
import time
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from config import load_settings  # noqa: E402
from schemas import (  # noqa: E402
    ColumnSource,
    ColumnSpec,
    DocumentResult,
    OutputSchema,
    PageResult,
    SheetSpec,
    Word,
)
from scripts.make_fixtures import build_fixtures  # noqa: E402
from services.excel_generator import export_workbook  # noqa: E402
from services.classification import classify_pages  # noqa: E402
from services.extraction import extract_page  # noqa: E402
from services.ingestion import ingest_document, validate_document_file  # noqa: E402
from services.ocr import find_tesseract, get_engine  # noqa: E402
from services.profiles import apply_profile  # noqa: E402
from services.schema_builder import suggest_schema  # noqa: E402
from services.validation import validate_result  # noqa: E402


def fallback_schema() -> OutputSchema:
    """A minimal valid structure so every processed document can export."""
    return OutputSchema(
        sheets=[
            SheetSpec(
                name="Extracted data",
                record_mode="document",
                columns=[
                    ColumnSpec(
                        key="source_file",
                        header="Source File",
                        type="text",
                        source=ColumnSource(kind="blank"),
                    ),
                    ColumnSpec(
                        key="source_page",
                        header="Source Page",
                        type="integer",
                        source=ColumnSource(kind="blank"),
                    ),
                ],
            )
        ]
    )


def run() -> int:
    """Process all synthetic fixtures end to end and return a process exit code."""
    settings = load_settings()
    binary = find_tesseract(settings.tesseract_cmd)
    engine = get_engine(
        {
            "TESSERACT_CMD": str(binary) if binary else "",
            "OCR_BACKEND": settings.ocr_backend,
            "OCR_LANGUAGE": settings.ocr_language,
            "OCR_TIMEOUT": settings.ocr_timeout,
        }
    )

    with tempfile.TemporaryDirectory() as tmp:
        fixture_dir = Path(tmp) / "fixtures"
        export_dir = Path(tmp) / "exports"
        fixtures = build_fixtures(fixture_dir)
        failures = 0
        print(f"Processing {len(fixtures)} fixtures with {type(engine).__name__}\n")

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
                page_results = []
                for page in pages:
                    words = [Word(**word) for word in page.words]
                    extraction = extract_page(
                        page.image, words, page.page_number
                    )
                    page_results.append(
                        PageResult(
                            page_number=page.page_number,
                            width=page.width,
                            height=page.height,
                            text=page.text,
                            words=words,
                            fields=extraction.fields,
                            tables=extraction.tables,
                        )
                    )
                result = DocumentResult(
                    job_id=f"fixture-{path.stem}"[:32],
                    file_name=path.name,
                    document_type=classify_pages(page_results),
                    pages=page_results,
                    review_required=True,
                )
                apply_profile(result)
                result.proposed_schema = suggest_schema(result)
                fallback = result.proposed_schema is None
                if result.proposed_schema is None:
                    result.proposed_schema = fallback_schema()

                report = validate_result(result, result.proposed_schema)
                if report.error_count:
                    raise RuntimeError(
                        f"{report.error_count} validation error(s) in the workbook preview"
                    )
                export_workbook(
                    export_dir / f"{path.stem}.xlsx",
                    result,
                    result.proposed_schema,
                    {
                        "records": report.records,
                        "issues": report.issues,
                        "summary": report.summary(),
                    },
                )
                workbook = load_workbook(export_dir / f"{path.stem}.xlsx")
                try:
                    if not workbook.sheetnames:
                        raise RuntimeError("The exported workbook has no sheets")
                finally:
                    workbook.close()

                elapsed = time.perf_counter() - started
                engines = ",".join(sorted({page.engine for page in pages}))
                confidence = (
                    sum(page.confidence for page in pages) / len(pages) if pages else 0
                )
                words = sum(len(page.words) for page in pages)
                fields = sum(len(page.fields) for page in page_results)
                tables = sum(len(page.tables) for page in page_results)
                document_type = result.document_type
                type_label = (
                    f"{document_type.label} {document_type.confidence:.2f}"
                    if document_type.label != "unknown"
                    else "unknown"
                )
                print(
                    f"  [OK  ] {path.name:<30} "
                    f"{len(pages)} page(s)  {engines:<13} "
                    f"{words:>4} words  {fields:>2} fields  {tables} tables  "
                    f"{confidence:0.3f} conf  {type_label:<20} "
                    f"{len(report.records):>2} rows  "
                    f"{len(report.issues):>2} flags  {elapsed:5.2f}s"
                )
                if fallback:
                    print("         WARNING: no fields or tables; source columns only.")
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
        print(
            f"All {len(fixtures)} fixtures produced a valid DocumentResult "
            "and an XLSX workbook."
        )
        return 0


if __name__ == "__main__":
    raise SystemExit(run())
