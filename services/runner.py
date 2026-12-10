from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import Flask

from db import (
    connect_db,
    get_job_record,
    recover_pending_jobs,
    update_job_record,
)
from schemas import DocumentResult, DocumentType, PageResult, Word
from services.classifier import load_classifier
from services.classification import CONTENT_DOCUMENT_TYPES, classify_pages
from services.extraction import extract_page
from services.ingestion import (
    IngestionError,
    iter_document_pages,
    save_page_png,
    validate_document_file,
)
from services.ocr import OcrError, OcrUnavailableError, get_engine
from services.profiles import apply_profile
from services.schema_suggester import generate_schema_suggestion
from services.storage import safe_job_dir, safe_join
from services.suggestion_store import write_suggestion

_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="docu-sheet-worker")
_active: set[str] = set()
_active_lock = threading.Lock()


def enqueue_job(app: Flask, job_id: str) -> None:
    """Submit a job to the single local worker (or run inline in tests)."""
    if app.config.get("RUN_JOBS_SYNC"):
        process_job(app, job_id)
        return

    with _active_lock:
        if job_id in _active:
            return
        _active.add(job_id)

    try:
        _executor.submit(_run_guarded, app, job_id)
    except RuntimeError:
        with _active_lock:
            _active.discard(job_id)
        raise


def _run_guarded(app: Flask, job_id: str) -> None:
    try:
        process_job(app, job_id)
    finally:
        with _active_lock:
            _active.discard(job_id)


def _confidence(pages: list[PageResult]) -> float | None:
    confidence_values = [
        word.confidence for page in pages for word in page.words
    ]
    if confidence_values:
        return round(sum(confidence_values) / len(confidence_values), 5)
    page_values = [
        page.words[0].confidence for page in pages if page.words
    ]
    if page_values:
        return round(sum(page_values) / len(page_values), 5)
    return None


def _write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def _document_type(app: Flask, pages: list[PageResult]) -> DocumentType:
    """Use an explicitly configured trained model, then fall back to rules."""
    model_path = (app.config.get("CLASSIFIER_MODEL_PATH") or "").strip()
    if model_path:
        try:
            bundle = load_classifier(model_path)
            prediction = bundle.predict(
                "\n".join(page.text for page in pages),
                threshold=float(app.config["CLASSIFICATION_CONFIDENCE_THRESHOLD"]),
            )
            if prediction.label in CONTENT_DOCUMENT_TYPES:
                return prediction
        except Exception as exc:  # noqa: BLE001 - optional model must not fail a job
            app.logger.warning(
                "The statistical classifier could not be used (%s); "
                "falling back to the rules baseline.",
                type(exc).__name__,
            )

    return classify_pages(
        pages,
        confidence_threshold=float(
            app.config["CLASSIFICATION_CONFIDENCE_THRESHOLD"]
        ),
    )


def process_job(app: Flask, job_id: str) -> None:
    """Process one queued job. Safe to call from a worker thread or a test."""
    data_dir = Path(app.config["DATA_DIR"])
    paths = app.config["PATHS"]
    connection = connect_db(data_dir)

    try:
        job = get_job_record(connection, job_id)
        if job is None:
            return
        if job["status"] not in {"queued", "processing"}:
            return

        update_job_record(
            connection,
            job_id,
            status="processing",
            progress=3,
            result_path=None,
            error=None,
        )

        upload_dir = safe_job_dir(paths["uploads"], job_id)
        source_path = safe_join(upload_dir, job["file_name"])
        if not source_path.is_file():
            raise IngestionError("The stored upload is missing. Upload the file again.")

        max_bytes = int(app.config["MAX_UPLOAD_MB"]) * 1024 * 1024
        max_pages = int(app.config["MAX_PAGES"])
        info = validate_document_file(
            source_path,
            job["file_ext"],
            max_bytes=max_bytes,
            max_pages=max_pages,
        )
        update_job_record(
            connection,
            job_id,
            pages=info.page_count,
            progress=8,
        )

        engine = get_engine(app.config)
        pages_dir = safe_job_dir(paths["pages"], job_id)
        pages_dir.mkdir(parents=True, exist_ok=True)

        page_results: list[PageResult] = []
        page_meta: list[dict[str, Any]] = []
        total_pages = max(1, info.page_count)

        for page in iter_document_pages(
            source_path,
            job["file_ext"],
            engine=engine,
            dpi=int(app.config["OCR_DPI"]),
            max_pages=max_pages,
        ):
            image_path = safe_join(pages_dir, f"page-{page.page_number:03d}.png")
            thumb_path = safe_join(
                pages_dir, f"page-{page.page_number:03d}-thumb.png"
            )
            save_page_png(page.image, image_path)
            save_page_png(page.image, thumb_path, max_width=480)

            words = [Word(**word) for word in page.words]
            extraction = None
            try:
                extraction = extract_page(
                    page.image,
                    words,
                    page.page_number,
                    low_confidence_threshold=float(
                        app.config["LOW_CONFIDENCE_THRESHOLD"]
                    ),
                )
            except Exception:  # pragma: no cover - extraction must not lose OCR
                app.logger.exception(
                    "Field/table extraction failed for job %s page %s",
                    job_id,
                    page.page_number,
                )

            page_results.append(
                PageResult(
                    page_number=page.page_number,
                    width=page.width,
                    height=page.height,
                    text=page.text,
                    words=words,
                    fields=extraction.fields if extraction else [],
                    tables=extraction.tables if extraction else [],
                )
            )
            page_meta.append(
                {
                    "page": page.page_number,
                    "width": page.width,
                    "height": page.height,
                    "engine": page.engine,
                    "psm": page.psm,
                    "skew_angle": page.skew_angle,
                    "preprocessing": page.preprocessing,
                    "word_count": page.word_count,
                    "confidence": page.confidence,
                    "field_count": len(extraction.fields) if extraction else 0,
                    "table_count": len(extraction.tables) if extraction else 0,
                }
            )

            progress = 10 + int(78 * page.page_number / total_pages)
            update_job_record(
                connection,
                job_id,
                progress=min(88, progress),
                pages=max(info.page_count, page.page_number),
            )

        result = DocumentResult(
            job_id=job_id,
            file_name=job["file_name"],
            document_type=_document_type(app, page_results),
            pages=page_results,
            review_required=True,
        )
        apply_profile(result)
        # A suggestion is not an approval. Keep proposed_schema empty until the
        # user explicitly saves the schema through the review workspace.
        result.proposed_schema = None
        try:
            suggestion = generate_schema_suggestion(result, app.config)
            write_suggestion(data_dir, job_id, suggestion)
        except Exception as exc:  # noqa: BLE001 - suggestions are optional
            app.logger.warning(
                "Schema suggestion failed for job %s (%s).",
                job_id,
                type(exc).__name__,
            )
        confidence = _confidence(page_results)

        update_job_record(connection, job_id, progress=92)
        result_path = f"results/{job_id}.json"
        meta_path = f"results/{job_id}.meta.json"
        _write_json(
            safe_join(paths["data"], result_path),
            result.model_dump(mode="json"),
        )
        _write_json(
            safe_join(paths["data"], meta_path),
            {
                "job_id": job_id,
                "file_name": job["file_name"],
                "kind": info.kind,
                "dpi": int(app.config["OCR_DPI"]),
                "pages": page_meta,
                "processed_at": datetime.now().isoformat(timespec="seconds"),
            },
        )

        update_job_record(
            connection,
            job_id,
            status="review",
            progress=100,
            pages=len(page_results),
            confidence=confidence,
            result_path=result_path,
            error=None,
        )
    except OcrUnavailableError as exc:
        update_job_record(
            connection,
            job_id,
            status="failed",
            progress=0,
            error=str(exc),
        )
    except OcrError as exc:
        update_job_record(
            connection,
            job_id,
            status="failed",
            progress=0,
            error=f"OCR failed: {exc}",
        )
    except IngestionError as exc:
        update_job_record(
            connection,
            job_id,
            status="failed",
            progress=0,
            error=str(exc),
        )
    except Exception as exc:  # pragma: no cover - defensive
        app.logger.error(
            "Job %s failed with %s", job_id, type(exc).__name__
        )
        update_job_record(
            connection,
            job_id,
            status="failed",
            progress=0,
            error="Processing failed unexpectedly. Try uploading the file again.",
        )
    finally:
        connection.close()


def recover_jobs(app: Flask) -> None:
    """Requeue jobs that were interrupted by a server restart."""
    if app.config.get("TESTING") or not app.config.get("START_JOB_WORKER", True):
        return
    with app.app_context():
        job_ids = recover_pending_jobs()
    for job_id in job_ids:
        enqueue_job(app, job_id)
