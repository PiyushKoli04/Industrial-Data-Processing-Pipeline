from __future__ import annotations

import json
import threading
import time
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from flask import Flask

from adapters import (
    AdapterError,
    OfflineAdapter,
    OfflineProcessingOutcome,
    RemoteAdapter,
)
from db import (
    connect_db,
    get_job_record,
    get_setting,
    recover_pending_jobs,
    update_job_record,
)
from schemas import DocumentResult, PageResult
from services.ingestion import IngestionError
from services.ocr import get_engine
from services.previews import write_page_previews
from services.schema_suggester import generate_schema_suggestion
from services.storage import StorageError, safe_job_dir, safe_join
from services.suggestion_store import write_suggestion

_executor = ThreadPoolExecutor(max_workers=3, thread_name_prefix="docu-sheet-worker")
_active: set[str] = set()
_futures: dict[str, Future] = {}
_active_lock = threading.Lock()

REMOTE_PAGE_ENGINE = "remote"


def enqueue_job(app: Flask, job_id: str) -> None:
    """Submit a job to the background worker pool (or run inline in tests)."""
    if app.config.get("RUN_JOBS_SYNC"):
        process_job(app, job_id)
        return

    with _active_lock:
        if job_id in _active:
            return
        _active.add(job_id)

    try:
        future = _executor.submit(_run_guarded, app, job_id)
    except RuntimeError:
        with _active_lock:
            _active.discard(job_id)
        raise
    with _active_lock:
        # If the job already finished before we stored the future, do not keep
        # a stale reference around.
        if job_id in _active:
            _futures[job_id] = future


def _run_guarded(app: Flask, job_id: str) -> None:
    """Run a job and always remove it from the active set."""
    try:
        process_job(app, job_id)
    finally:
        with _active_lock:
            _active.discard(job_id)
            _futures.pop(job_id, None)


def cancel_or_wait_jobs(job_ids: Iterable[str], timeout: float = 30.0) -> list[str]:
    """Cancel queued jobs and wait for running ones to stop.

    Returns the ids that are still running after ``timeout`` seconds. Pending
    (not yet started) futures are cancelled and treated as stopped. This is
    used before account deletion so the worker cannot recreate files after
    they have been removed.
    """
    remaining = {str(job_id) for job_id in job_ids}
    if not remaining:
        return []
    deadline = time.monotonic() + max(0.0, float(timeout))
    with _active_lock:
        for job_id in list(remaining):
            future = _futures.get(job_id)
            if future is not None and future.cancel():
                _futures.pop(job_id, None)
                _active.discard(job_id)
                remaining.discard(job_id)
    while remaining:
        with _active_lock:
            still_running = remaining & _active
        if not still_running:
            return []
        if time.monotonic() >= deadline:
            return sorted(still_running)
        time.sleep(0.02)


def _confidence(pages: list[PageResult]) -> float | None:
    """Compute the mean word confidence across all pages, or None."""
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
    """Atomically write a JSON payload to the target path."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)


def _remote_page_meta(result: DocumentResult) -> list[dict[str, Any]]:
    """Build UI-only page metadata for a remote result without page images."""
    pages: list[dict[str, Any]] = []
    for page in result.pages:
        confidence = (
            round(
                sum(word.confidence for word in page.words) / len(page.words),
                5,
            )
            if page.words
            else 0.0
        )
        pages.append(
            {
                "page": page.page_number,
                "width": page.width,
                "height": page.height,
                "engine": REMOTE_PAGE_ENGINE,
                "psm": None,
                "skew_angle": 0.0,
                "preprocessing": ["online-service"],
                "word_count": len(page.words),
                "confidence": confidence,
                "field_count": len(page.fields),
                "table_count": len(page.tables),
            }
        )
    return pages


def _process_offline(
    app: Flask,
    connection: Any,
    job_id: str,
    source_path: Path,
    job: dict[str, Any],
) -> OfflineProcessingOutcome:
    """Run the local offline OCR adapter for a job."""
    adapter = OfflineAdapter(app.config)
    pages_dir = safe_job_dir(app.config["PATHS"]["pages"], job_id)

    def on_progress(done: int, total: int) -> None:
        """Update job progress and stage as pages finish processing."""
        total = max(1, total)
        pct = min(88, 10 + int(78 * done / total))
        stage = "reading" if pct < 50 else "extracting"
        update_job_record(
            connection,
            job_id,
            progress=pct,
            pages=done,
            stage=stage,
            page_current=done,
            page_total=total,
        )

    try:
        payload = source_path.read_bytes()
    except OSError as exc:
        raise AdapterError("The stored upload could not be read.") from exc

    try:
        engine = get_engine(app.config)
    except Exception as exc:  # the error is surfaced through the adapter path
        raise AdapterError(
            f"OCR could not be configured: {exc}"
        ) from exc

    return adapter.process_document(
        payload,
        job["file_name"],
        job_id=job_id,
        pages_dir=pages_dir,
        on_progress=on_progress,
        engine=engine,
    )


def _process_online(
    app: Flask,
    connection: Any,
    job_id: str,
    source_path: Path,
    job: dict[str, Any],
) -> OfflineProcessingOutcome:
    """Run the remote processing adapter and render local previews."""
    adapter = RemoteAdapter(
        base_url=str(app.config.get("REMOTE_SERVICE_URL") or ""),
        token=str(app.config.get("REMOTE_SERVICE_TOKEN") or ""),
        timeout=float(app.config.get("REMOTE_TIMEOUT", 120)),
        connect_timeout=float(app.config.get("REMOTE_CONNECT_TIMEOUT", 5)),
        health_timeout=float(app.config.get("REMOTE_HEALTH_TIMEOUT", 5)),
        max_upload_bytes=int(app.config["REMOTE_MAX_UPLOAD_MB"]) * 1024 * 1024,
        verify=bool(app.config.get("REMOTE_VERIFY_TLS", True)),
    )
    try:
        payload = source_path.read_bytes()
    except OSError as exc:
        raise AdapterError("The stored upload could not be read.") from exc

    update_job_record(connection, job_id, progress=12, stage="reading", page_current=1, page_total=1)
    result = adapter.process(payload, job["file_name"], job_id=job_id)
    try:
        # The source upload is still local. Render previews from it so
        # Connected-mode jobs show the same page viewer as Standard mode.
        pages_dir = safe_job_dir(app.config["PATHS"]["pages"], job_id)
        write_page_previews(
            source_path,
            str(job.get("file_ext") or ""),
            pages_dir,
            dpi=int(app.config.get("OCR_DPI", 300)),
            max_pages=max(1, len(result.pages)),
        )
    except (IngestionError, StorageError, OSError, ValueError, RuntimeError) as exc:
        app.logger.warning(
            "Page previews could not be generated for job %s (%s).",
            job_id,
            type(exc).__name__,
        )
    update_job_record(
        connection,
        job_id,
        progress=88,
        pages=len(result.pages),
        stage="extracting",
        page_current=len(result.pages),
        page_total=len(result.pages),
    )
    return OfflineProcessingOutcome(
        result=result,
        page_meta=_remote_page_meta(result),
        kind="remote",
        page_count=len(result.pages),
    )


def process_job(app: Flask, job_id: str) -> None:
    """Process one queued job. Safe to call from a worker thread or a test.

    A remote failure is never retried automatically. The job is marked failed
    with ``fallback_available`` set, and the user must explicitly ask for the
    offline fallback through the job page.
    """
    data_dir = Path(app.config["DATA_DIR"])
    paths = app.config["PATHS"]
    connection = connect_db(data_dir)
    mode = "offline"

    try:
        job = get_job_record(connection, job_id)
        if job is None:
            return
        if job["status"] not in {"queued", "processing"}:
            return

        mode = str(job.get("processing_mode") or "offline").strip().lower()
        if mode not in {"offline", "online"}:
            mode = "offline"
        update_job_record(
            connection,
            job_id,
            status="processing",
            progress=3,
            stage="uploaded",
            result_path=None,
            error=None,
            error_message=None,
            processing_mode=mode,
            fallback_available=0,
            document_type=None,
            document_type_confidence=None,
        )

        upload_dir = safe_job_dir(paths["uploads"], job_id)
        # Jobs created before the stored_name migration fall back to the
        # sanitized original name.
        source_path = safe_join(
            upload_dir,
            str(job.get("stored_name") or job["file_name"]),
        )
        if not source_path.is_file():
            raise AdapterError("The stored upload is missing. Upload the file again.")

        update_job_record(connection, job_id, stage="reading", progress=10)
        if mode == "online":
            outcome = _process_online(app, connection, job_id, source_path, job)
        else:
            outcome = _process_offline(app, connection, job_id, source_path, job)

        update_job_record(connection, job_id, stage="classifying", progress=90)
        result = outcome.result

        # A suggestion is not an approval. Keep proposed_schema empty unless
        # auto-approve below explicitly approves the generated schema.
        result.proposed_schema = None

        auto_approve_setting = get_setting(connection, "auto_approve", "0") == "1"
        threshold = float(
            app.config.get("AUTO_APPROVE_THRESHOLD", 0.85)
        )

        doc_conf = (
            result.document_type.confidence if result.document_type else 0.0
        )
        all_field_confs = [
            field.confidence
            for page in result.pages
            for field in page.fields
            if field.confidence is not None
        ]
        min_field_conf = min(all_field_confs) if all_field_confs else 0.0

        auto_approved = 0
        status = "review"
        review_status = "needs_review"

        if (
            auto_approve_setting
            and doc_conf >= threshold
            and min_field_conf >= threshold
        ):
            # Generate or suggest rule-based schema and mark approved
            from services.schema_builder import suggest_schema

            try:
                suggested_schema = suggest_schema(result)
                if suggested_schema is not None:
                    result.proposed_schema = suggested_schema
                    auto_approved = 1
                    status = "ready"
                    review_status = "ready"
            except Exception:  # noqa: BLE001 - auto-approve is best effort
                pass

        try:
            suggestion = generate_schema_suggestion(result, app.config)
            write_suggestion(data_dir, job_id, suggestion)
        except Exception as exc:  # noqa: BLE001 - suggestions are optional
            app.logger.warning(
                "Schema suggestion failed for job %s (%s).",
                job_id,
                type(exc).__name__,
            )
        confidence = _confidence(result.pages)

        update_job_record(connection, job_id, progress=92, stage="ready")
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
                "kind": outcome.kind,
                "processing_mode": mode,
                "dpi": (
                    int(app.config["OCR_DPI"]) if mode == "offline" else None
                ),
                "pages": outcome.page_meta,
                "processed_at": datetime.now().isoformat(timespec="seconds"),
            },
        )

        update_job_record(
            connection,
            job_id,
            status=status,
            progress=100,
            pages=len(result.pages),
            confidence=confidence,
            result_path=result_path,
            error=None,
            error_message=None,
            fallback_available=0,
            document_type=result.document_type.label,
            document_type_confidence=result.document_type.confidence,
            stage="ready",
            page_current=len(result.pages),
            page_total=len(result.pages),
            review_status=review_status,
            auto_approved=auto_approved,
        )
    except AdapterError as exc:
        fallback = mode == "online" and exc.fallback_allowed
        app.logger.warning(
            "Job %s failed with %s.", job_id, type(exc).__name__
        )
        update_job_record(
            connection,
            job_id,
            status="failed",
            progress=0,
            error=str(exc),
            error_message=str(exc),
            stage="failed",
            fallback_available=1 if fallback else 0,
        )
    except Exception as exc:  # noqa: BLE001 - defensive
        app.logger.error(
            "Job %s failed with %s", job_id, type(exc).__name__
        )
        err_msg = "Processing failed unexpectedly. Try uploading the file again."
        update_job_record(
            connection,
            job_id,
            status="failed",
            progress=0,
            error=err_msg,
            error_message=err_msg,
            stage="failed",
            fallback_available=0,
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
