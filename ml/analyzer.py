"""Document analysis orchestration.

The analyzer accepts the existing ``DocumentResult`` and returns a separate
``DocumentAnalysis``. It does not run OCR, mutate the result, or persist
anything. Models are injected so tests can exercise every branch without
loading PyTorch.

Classification policy:

* Both fine-tuned models agree -> use the model label.
* The models disagree -> keep the rules fallback and require review.
* Only one model predicts -> use it only above the threshold, and still
  require review because there is no second opinion.
* No fine-tuned model predicts -> rules fallback, never a fabricated label.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Mapping, Sequence

from schemas import DocumentResult, PageResult
from services.classification import classify_pages

from .config import BASE_DIR, MLSettings
from .corrections import VerifiedRecordProvider, suggest_corrections
from .field_schema import DocumentFieldSchema, load_field_schemas
from .missing import detect_missing_fields
from .models.base import ModelPagePrediction, PageClassifier
from .schemas import (
    ClassificationPrediction,
    DocumentAnalysis,
    MissingField,
    PagePrediction,
)
from .taxonomy import LabelConfig, load_label_config, rules_label

logger = logging.getLogger(__name__)

MODEL_LABELS = ("layoutlmv3", "bert")
REVIEW_STATUSES = {
    "missing",
    "incorrectly_extracted",
    "invalid_format",
    "low_confidence",
}


def _aggregate(
    predictions: Sequence[ModelPagePrediction],
) -> tuple[str | None, float | None]:
    """Confidence-weighted vote across pages, with stable first-page ties."""

    totals: dict[str, float] = {}
    counts: dict[str, int] = {}
    first_seen: dict[str, int] = {}
    for index, prediction in enumerate(predictions):
        if prediction.label is None or prediction.confidence is None:
            continue
        label = prediction.label
        totals[label] = totals.get(label, 0.0) + float(prediction.confidence)
        counts[label] = counts.get(label, 0) + 1
        first_seen.setdefault(label, index)

    if not totals:
        return None, None
    best = max(
        totals,
        key=lambda label: (totals[label], -first_seen[label]),
    )
    confidence = totals[best] / counts[best]
    return best, max(0.0, min(1.0, confidence))


def _combine_status(
    statuses: Sequence[str],
    predictions: Sequence[ModelPagePrediction],
) -> str:
    """Combine per-model or per-page statuses into a single overall status."""
    if any(status == "fine_tuned" for status in statuses):
        return "fine_tuned"
    if any(status == "error" for status in statuses):
        return "error"
    if all(status == "unavailable" for status in statuses):
        return "unavailable"
    if any(status == "not_fine_tuned" for status in statuses):
        return "not_fine_tuned"
    if predictions and all(item.status == "error" for item in predictions):
        return "error"
    return "unavailable"


class DocumentAnalyzer:
    """Combine model predictions, the rules baseline and field schemas."""

    def __init__(
        self,
        *,
        layoutlmv3: PageClassifier | None = None,
        bert: PageClassifier | None = None,
        field_schemas: Mapping[str, DocumentFieldSchema] | None = None,
        label_config: LabelConfig | None = None,
        verified_provider: VerifiedRecordProvider | None = None,
        classification_threshold: float = 0.70,
        field_confidence_threshold: float = 0.75,
        rules_confidence_threshold: float = 0.55,
        classify_max_pages: int = 5,
        max_concurrency: int = 1,
        settings: MLSettings | None = None,
    ) -> None:
        """Initialize the analyzer with classifiers, schemas, and thresholds."""
        self.layoutlmv3 = layoutlmv3
        self.bert = bert
        self.label_config = label_config or (
            load_label_config(settings.labels_path)
            if settings is not None
            else load_label_config()
        )
        if field_schemas is None:
            source = settings or MLSettings()
            field_schemas = load_field_schemas(source.field_schema_path)
        self.field_schemas = dict(field_schemas)
        self.verified_provider = verified_provider
        self.classification_threshold = classification_threshold
        self.field_confidence_threshold = field_confidence_threshold
        self.rules_confidence_threshold = rules_confidence_threshold
        self.classify_max_pages = max(1, classify_max_pages)
        self._inference_slots = (
            threading.BoundedSemaphore(max_concurrency)
            if max_concurrency > 1
            else None
        )

    def _predict(
        self,
        classifier: PageClassifier | None,
        page: PageResult,
    ) -> ModelPagePrediction:
        """Run one classifier on a page and return an error prediction on failure."""
        if classifier is None:
            return ModelPagePrediction(
                label=None,
                confidence=None,
                status="unavailable",
                error="No classifier was configured.",
            )

        started = time.perf_counter()
        try:
            if self._inference_slots is not None:
                with self._inference_slots:
                    prediction = classifier.predict_page(page)
            else:
                prediction = classifier.predict_page(page)
        except Exception as exc:  # noqa: BLE001 - one model must not stop analysis
            logger.warning(
                "ML model %s failed on page %d (%s).",
                classifier.name,
                page.page_number,
                type(exc).__name__,
            )
            return ModelPagePrediction(
                label=None,
                confidence=None,
                status="error",
                error=type(exc).__name__,
            )

        elapsed_ms = (time.perf_counter() - started) * 1000.0
        logger.info(
            "ML model=%s page=%d label=%s confidence=%s status=%s duration_ms=%.1f",
            classifier.name,
            page.page_number,
            prediction.label,
            prediction.confidence,
            prediction.status,
            elapsed_ms,
        )
        return prediction

    def _rules_fallback(
        self,
        pages: Sequence[PageResult],
    ) -> tuple[str, float, str]:
        """Classify pages with the rules engine and map the result to a canonical label."""
        rules = classify_pages(
            pages,
            confidence_threshold=self.rules_confidence_threshold,
        )
        label = rules_label(rules.label, self.label_config)
        if rules.label == "unknown" or label == "other_unknown":
            # ``other_unknown`` is a bucket, not a confident category. Report
            # zero confidence rather than the rules score for another class.
            return label, 0.0, "rules_fallback" if rules.label != "unknown" else "none"
        return label, float(rules.confidence), "rules_fallback"

    def _classification(
        self,
        pages: Sequence[PageResult],
    ) -> tuple[ClassificationPrediction, str]:
        """Combine LayoutLMv3, BERT, and rules fallback into a document classification."""
        started = time.perf_counter()
        layout_predictions: list[ModelPagePrediction] = []
        bert_predictions: list[ModelPagePrediction] = []
        per_page: list[PagePrediction] = []

        for page in pages:
            layout_prediction = self._predict(self.layoutlmv3, page)
            bert_prediction = self._predict(self.bert, page)
            layout_predictions.append(layout_prediction)
            bert_predictions.append(bert_prediction)
            per_page.append(
                PagePrediction(
                    page=page.page_number,
                    layoutlmv3_prediction=layout_prediction.label,
                    layoutlmv3_confidence=layout_prediction.confidence,
                    bert_prediction=bert_prediction.label,
                    bert_confidence=bert_prediction.confidence,
                )
            )

        layout_label, layout_confidence = _aggregate(layout_predictions)
        bert_label, bert_confidence = _aggregate(bert_predictions)
        layout_status = _combine_status(
            [item.status for item in layout_predictions],
            layout_predictions,
        )
        bert_status = _combine_status(
            [item.status for item in bert_predictions],
            bert_predictions,
        )
        model_status = _combine_status(
            [layout_status, bert_status],
            [*layout_predictions, *bert_predictions],
        )
        inference_ms = round((time.perf_counter() - started) * 1000.0, 2)

        agreement = False
        review_reason: str | None = None
        source = "none"
        confidence = 0.0

        if layout_label is not None and bert_label is not None:
            if layout_label == bert_label:
                agreement = True
                document_type = layout_label
                confidence = min(layout_confidence or 0.0, bert_confidence or 0.0)
                source = "models"
                if confidence < self.classification_threshold:
                    review_reason = (
                        "Both models agree, but confidence is below the "
                        "review threshold."
                    )
            else:
                document_type, confidence, source = self._rules_fallback(pages)
                review_reason = (
                    f"Models disagree ({layout_label} vs {bert_label}); "
                    "the rules fallback was used."
                )
        elif layout_label is not None or bert_label is not None:
            document_type = layout_label or bert_label or "other_unknown"
            confidence = layout_confidence if layout_label is not None else (bert_confidence or 0.0)
            if confidence >= self.classification_threshold:
                source = "models"
                review_reason = (
                    "Only one model produced a prediction; a second opinion "
                    "is unavailable."
                )
            else:
                document_type, confidence, source = self._rules_fallback(pages)
                review_reason = (
                    "The available model prediction is below the review "
                    "threshold; the rules fallback was used."
                )
        else:
            document_type, confidence, source = self._rules_fallback(pages)
            review_reason = (
                "No fine-tuned model produced a prediction; the rules "
                "fallback was used."
            )

        if document_type == "other_unknown" and source == "models":
            review_reason = (
                "The models selected the Other/Unknown bucket; manual review "
                "is required."
            )

        classification = ClassificationPrediction(
            layoutlmv3_prediction=layout_label,
            bert_prediction=bert_label,
            confidence=max(0.0, min(1.0, confidence)),
            agreement=agreement,
            layoutlmv3_confidence=layout_confidence,
            bert_confidence=bert_confidence,
            model_status=model_status,  # type: ignore[arg-type]
            layoutlmv3_status=layout_status,  # type: ignore[arg-type]
            bert_status=bert_status,  # type: ignore[arg-type]
            classification_source=source,  # type: ignore[arg-type]
            review_reason=review_reason,
            per_page=per_page,
            inference_ms=inference_ms,
        )
        return classification, document_type

    def analyze(self, result: DocumentResult) -> DocumentAnalysis:
        """Analyze an OCR result for document type, missing fields, and safe corrections."""
        from .errors import InvalidOcrError

        if not result.pages:
            raise InvalidOcrError("The document has no pages to analyze.")
        pages = list(result.pages[: self.classify_max_pages])
        if not any(page.words or page.text.strip() for page in pages):
            raise InvalidOcrError(
                "The OCR output is empty; there is nothing to analyze."
            )

        started = time.perf_counter()
        classification, document_type = self._classification(pages)
        schema = self.field_schemas.get(document_type)
        missing_fields: list[MissingField] = detect_missing_fields(
            result,
            schema,
            low_confidence_threshold=self.field_confidence_threshold,
        )
        corrections = suggest_corrections(
            result,
            missing_fields,
            schema,
            self.verified_provider,
            document_type=document_type,
            low_confidence_threshold=self.field_confidence_threshold,
        )

        review_required = bool(
            classification.classification_source != "models"
            or not classification.agreement
            or classification.confidence < self.classification_threshold
            or classification.model_status != "fine_tuned"
            or any(item.status in REVIEW_STATUSES for item in missing_fields)
            or corrections
        )

        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 2)
        logger.info(
            "ML analysis job=%s pages=%d document_type=%s source=%s "
            "missing=%d corrections=%d review=%s duration_ms=%.1f",
            result.job_id,
            len(pages),
            document_type,
            classification.classification_source,
            len(missing_fields),
            len(corrections),
            review_required,
            elapsed_ms,
        )

        return DocumentAnalysis(
            document_type=document_type,
            classification=classification,
            missing_fields=missing_fields,
            corrections=corrections,
            manual_review_required=review_required,
            pages_analyzed=len(pages),
        )


def build_analyzer(
    settings: MLSettings | None = None,
    *,
    layoutlmv3: PageClassifier | None = None,
    bert: PageClassifier | None = None,
    verified_provider: VerifiedRecordProvider | None = None,
) -> DocumentAnalyzer:
    """Build an analyzer from settings, loading models only if requested."""

    settings = settings or MLSettings()
    if layoutlmv3 is None or bert is None:
        from .models.registry import get_registry

        registry = get_registry(settings)
        layoutlmv3 = layoutlmv3 or registry.layoutlmv3
        bert = bert or registry.bert

    provider = verified_provider
    if provider is None and settings.verified_records:
        from services.verified_records import DbVerifiedRecordProvider

        provider = DbVerifiedRecordProvider(
            settings.verified_db_path or BASE_DIR / "data"
        )

    return DocumentAnalyzer(
        layoutlmv3=layoutlmv3,
        bert=bert,
        settings=settings,
        verified_provider=provider,
        classification_threshold=settings.confidence_threshold,
        field_confidence_threshold=settings.field_confidence_threshold,
        rules_confidence_threshold=settings.rules_confidence_threshold,
        classify_max_pages=settings.classify_max_pages,
        max_concurrency=settings.max_concurrency,
    )
