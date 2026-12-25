"""Local processing adapter.

The offline pipeline used to live inside ``services.runner``. It now lives
behind the same ``ProcessingAdapter`` contract as the remote service so both
modes share validation, extraction and contract checks.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from adapters.base import (
    AdapterError,
    AdapterHealth,
    AdapterProcessingError,
    AdapterValidationError,
)
from schemas import DocumentResult, DocumentType, PageResult, Word
from services.classification import CONTENT_DOCUMENT_TYPES, classify_pages
from services.classifier import load_classifier
from services.extraction import extract_page
from services.ingestion import (
    IngestionError,
    iter_document_pages,
    save_page_png,
    validate_document_file,
)
from services.ocr import OcrEngine, OcrError, OcrUnavailableError, get_engine
from services.profiles import apply_profile
from services.storage import (
    JOB_ID_PATTERN,
    InvalidUploadError,
    validate_upload_metadata,
)

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[int, int], None]


@dataclass
class OfflineProcessingOutcome:
    """A contract result plus local-only artifacts metadata."""

    result: DocumentResult
    page_meta: list[dict[str, Any]] = field(default_factory=list)
    kind: str = "unknown"
    page_count: int = 0


def resolve_job_id(job_id: str | None) -> str:
    """Return a storage-safe job id, generating one when none is supplied."""
    if job_id is None or not str(job_id).strip():
        return uuid.uuid4().hex
    candidate = str(job_id).strip()
    if not JOB_ID_PATTERN.fullmatch(candidate):
        raise AdapterValidationError("The job identifier is not valid.")
    return candidate


def _remove_tree(path: Path) -> None:
    """Best-effort cleanup that tolerates Windows file-map locks."""
    for attempt in range(3):
        try:
            shutil.rmtree(path)
            return
        except FileNotFoundError:
            return
        except OSError:
            if attempt == 2:
                shutil.rmtree(path, ignore_errors=True)
                return
            time.sleep(0.1)


class OfflineAdapter:
    """Run the full local ingestion, OCR and extraction pipeline."""

    name = "offline"

    def __init__(self, config: Mapping[str, Any] | None = None) -> None:
        """Initialize the offline adapter with optional configuration overrides."""
        self.config: dict[str, Any] = dict(config or {})

    # -- ProcessingAdapter -------------------------------------------------
    def process(
        self,
        file_bytes: bytes,
        file_name: str,
        *,
        job_id: str | None = None,
    ) -> DocumentResult:
        """Process a document locally and return its DocumentResult."""
        return self.process_document(
            file_bytes,
            file_name,
            job_id=job_id,
        ).result

    def health(self) -> AdapterHealth:
        """Report that local document processing is available."""
        return AdapterHealth(ok=True, detail="Document processing is ready.")

    # -- Local entry point -------------------------------------------------
    def process_document(
        self,
        file_bytes: bytes,
        file_name: str,
        *,
        job_id: str | None = None,
        pages_dir: Path | None = None,
        on_progress: ProgressCallback | None = None,
        engine: OcrEngine | None = None,
    ) -> OfflineProcessingOutcome:
        """Process one document and optionally write page previews.

        ``pages_dir`` is a local-only convenience used by the review workspace.
        It never forms part of the ``DocumentResult`` contract.
        """
        if not isinstance(file_bytes, (bytes, bytearray)) or not file_bytes:
            raise AdapterValidationError("The uploaded file is empty.")

        resolved_job_id = resolve_job_id(job_id)
        max_bytes = int(self.config.get("MAX_UPLOAD_MB", 50)) * 1024 * 1024
        max_pages = int(self.config.get("MAX_PAGES", 100))

        try:
            safe_name, extension = validate_upload_metadata(
                file_name,
                len(file_bytes),
                max_bytes,
            )
        except InvalidUploadError as exc:
            raise AdapterValidationError(str(exc)) from exc

        temporary_dir = Path(tempfile.mkdtemp(prefix="docu-sheet-offline-"))
        try:
            source_path = temporary_dir / safe_name
            source_path.write_bytes(bytes(file_bytes))

            try:
                info = validate_document_file(
                    source_path,
                    extension,
                    max_bytes=max_bytes,
                    max_pages=max_pages,
                )
            except IngestionError as exc:
                raise AdapterValidationError(str(exc)) from exc

            try:
                active_engine = engine or get_engine(self.config)
            except OcrUnavailableError as exc:
                raise AdapterValidationError(str(exc)) from exc

            page_results: list[PageResult] = []
            page_meta: list[dict[str, Any]] = []
            total_pages = max(1, info.page_count)

            if pages_dir is not None:
                pages_dir.mkdir(parents=True, exist_ok=True)

            try:
                for page in iter_document_pages(
                    source_path,
                    extension,
                    engine=active_engine,
                    dpi=int(self.config.get("OCR_DPI", 300)),
                    max_pages=max_pages,
                ):
                    if pages_dir is not None:
                        image_path = pages_dir / f"page-{page.page_number:03d}.png"
                        thumb_path = pages_dir / f"page-{page.page_number:03d}-thumb.png"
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
                                self.config.get("LOW_CONFIDENCE_THRESHOLD", 0.75)
                            ),
                        )
                    except Exception:  # noqa: BLE001 - extraction must not lose OCR
                        logger.warning(
                            "Field/table extraction failed for job %s page %s",
                            resolved_job_id,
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
                            "field_count": (
                                len(extraction.fields) if extraction else 0
                            ),
                            "table_count": (
                                len(extraction.tables) if extraction else 0
                            ),
                        }
                    )

                    if on_progress is not None:
                        try:
                            on_progress(page.page_number, total_pages)
                        except Exception:  # noqa: BLE001 - progress is optional
                            logger.warning(
                                "Progress callback failed for job %s",
                                resolved_job_id,
                            )
            except (OcrUnavailableError, OcrError, IngestionError) as exc:
                raise AdapterValidationError(str(exc)) from exc

            result = DocumentResult(
                job_id=resolved_job_id,
                file_name=safe_name,
                document_type=self._document_type(page_results),
                pages=page_results,
                review_required=True,
            )
            apply_profile(result)
            # Suggestions are generated by the runner as a sidecar. They are
            # never an approval and must not populate proposed_schema.
            result.proposed_schema = None
            return OfflineProcessingOutcome(
                result=result,
                page_meta=page_meta,
                kind=info.kind,
                page_count=info.page_count,
            )
        except AdapterError:
            raise
        except Exception as exc:
            logger.error(
                "Local processing failed for job %s (%s)",
                resolved_job_id,
                type(exc).__name__,
            )
            raise AdapterProcessingError(
                "Processing failed unexpectedly. Try uploading the file again."
            ) from exc
        finally:
            _remove_tree(temporary_dir)

    # -- Classification ----------------------------------------------------
    def _document_type(self, pages: list[PageResult]) -> DocumentType:
        """Use a configured model, then fall back to the deterministic rules."""
        model_path = str(self.config.get("CLASSIFIER_MODEL_PATH") or "").strip()
        if model_path:
            try:
                bundle = load_classifier(model_path)
                prediction = bundle.predict(
                    "\n".join(page.text for page in pages),
                    threshold=float(
                        self.config.get("CLASSIFICATION_CONFIDENCE_THRESHOLD", 0.55)
                    ),
                )
                if prediction.label in CONTENT_DOCUMENT_TYPES:
                    return prediction
            except Exception as exc:  # noqa: BLE001 - optional model must not fail
                logger.warning(
                    "The statistical classifier could not be used (%s); "
                    "falling back to the rules baseline.",
                    type(exc).__name__,
                )

        return classify_pages(
            pages,
            confidence_threshold=float(
                self.config.get("CLASSIFICATION_CONFIDENCE_THRESHOLD", 0.55)
            ),
        )
