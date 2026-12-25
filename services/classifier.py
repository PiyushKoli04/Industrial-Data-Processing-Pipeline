"""Gated TF-IDF / logistic-regression document classifier.

The Phase 3 plan calls for a trained classifier, but training is only honest
once every supported content type has at least 30 verified labels and
``unknown`` has at least 20. This module therefore contains the complete
training and inference path while refusing to train below that gate.

scikit-learn and joblib are optional imports. The offline app does not need them
to run the rules baseline; they are imported only when training or loading a
model.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol, Sequence

from schemas import DocumentType
from services.classification import (
    CONTENT_DOCUMENT_TYPES,
    DEFAULT_CONFIDENCE_THRESHOLD,
    DOCUMENT_TYPES,
    MIN_LABELLED_SAMPLES,
    MIN_UNKNOWN_SAMPLES,
)
from services.labels import DocumentLabel, LabelSupport, support_counts


class ClassifierError(RuntimeError):
    """The classifier could not be trained, loaded or used."""


class ClassifierGateError(ClassifierError):
    """Training was requested before the verified-sample gate was met."""


class ClassifierDependencyError(ClassifierError):
    """scikit-learn or joblib is not installed."""


@dataclass(frozen=True)
class TrainingReadiness:
    ready: bool
    support: LabelSupport
    blockers: tuple[str, ...]


def check_training_readiness(
    labels: Sequence[DocumentLabel],
    *,
    min_samples: int = MIN_LABELLED_SAMPLES,
    min_unknown: int = MIN_UNKNOWN_SAMPLES,
) -> TrainingReadiness:
    """Check whether verified label counts meet the thresholds required for training."""
    support = support_counts(
        labels,
        min_samples=min_samples,
        min_unknown=min_unknown,
    )
    blockers: list[str] = []
    for label in DOCUMENT_TYPES:
        required = support.required[label]
        verified = support.verified[label]
        if verified < required:
            blockers.append(
                f"{label}: {verified}/{required} verified "
                f"({required - verified} more needed)"
            )
    return TrainingReadiness(
        ready=not blockers,
        support=support,
        blockers=tuple(blockers),
    )


class ProbabilityPipeline(Protocol):
    classes_: Sequence[str]

    def predict_proba(self, texts: Sequence[str]) -> Sequence[Sequence[float]]:
        """Return per-class probability vectors for each input text."""
        ...


@dataclass(frozen=True)
class ClassifierBundle:
    pipeline: ProbabilityPipeline
    labels: tuple[str, ...]
    trained_at: str
    support: dict[str, int] = field(default_factory=dict)
    metrics: dict[str, float | int] = field(default_factory=dict)
    version: int = 1

    def predict(
        self,
        text: str,
        threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
    ) -> DocumentType:
        """Predict a document type from text, returning unknown below the confidence threshold."""
        probabilities = self.pipeline.predict_proba([text])[0]
        classes = [str(label) for label in self.pipeline.classes_]
        if len(probabilities) != len(classes):
            raise ClassifierError("The classifier returned an unexpected probability shape.")

        best_index = max(range(len(probabilities)), key=lambda index: probabilities[index])
        label = classes[best_index]
        confidence = float(probabilities[best_index])
        if label not in CONTENT_DOCUMENT_TYPES:
            return DocumentType()
        if confidence < threshold:
            return DocumentType()
        return DocumentType(
            label=label,
            confidence=round(min(0.99, max(0.0, confidence)), 4),
        )


def _require_sklearn() -> Any:
    """Lazily import and return required scikit-learn classes and metric helpers."""
    try:
        from sklearn.feature_extraction.text import TfidfVectorizer
        from sklearn.linear_model import LogisticRegression
        from sklearn.metrics import accuracy_score, f1_score
        from sklearn.model_selection import train_test_split
        from sklearn.pipeline import Pipeline
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ClassifierDependencyError(
            "Install scikit-learn before training: pip install scikit-learn"
        ) from exc
    return {
        "TfidfVectorizer": TfidfVectorizer,
        "LogisticRegression": LogisticRegression,
        "accuracy_score": accuracy_score,
        "f1_score": f1_score,
        "train_test_split": train_test_split,
        "Pipeline": Pipeline,
    }


def train_classifier(
    samples: Sequence[tuple[str, str]],
    readiness: TrainingReadiness,
    *,
    test_size: float = 0.2,
    random_state: int = 42,
) -> ClassifierBundle:
    """Train the gated classifier from ``(text, label)`` samples."""
    if not readiness.ready:
        raise ClassifierGateError(
            "Training refused: " + "; ".join(readiness.blockers)
        )

    cleaned: list[tuple[str, str]] = []
    for text, label in samples:
        cleaned_text = " ".join((text or "").split())
        if not cleaned_text:
            raise ClassifierError("Every labelled document must provide usable text.")
        if label not in DOCUMENT_TYPES:
            raise ClassifierError(f"Unsupported document label: {label}")
        cleaned.append((cleaned_text, label))

    labels = [label for _, label in cleaned]
    if len(set(labels)) < 2:
        raise ClassifierError("At least two document types are needed for training.")

    sample_counts = Counter(labels)
    for label in DOCUMENT_TYPES:
        required = readiness.support.required[label]
        if sample_counts.get(label, 0) < required:
            raise ClassifierGateError(
                "Training refused: samples do not cover the verified gate for "
                f"{label} ({sample_counts.get(label, 0)}/{required})."
            )

    sklearn = _require_sklearn()
    texts = [text for text, _ in cleaned]
    train_texts, test_texts, train_labels, test_labels = sklearn["train_test_split"](
        texts,
        labels,
        test_size=test_size,
        random_state=random_state,
        stratify=labels,
    )

    pipeline = sklearn["Pipeline"](
        [
            (
                "tfidf",
                sklearn["TfidfVectorizer"](
                    ngram_range=(1, 2),
                    min_df=1,
                    sublinear_tf=True,
                    strip_accents="unicode",
                ),
            ),
            (
                "classifier",
                sklearn["LogisticRegression"](
                    max_iter=1000,
                    class_weight="balanced",
                    random_state=random_state,
                ),
            ),
        ]
    )
    pipeline.fit(train_texts, train_labels)
    predictions = pipeline.predict(test_texts)
    metrics = {
        "accuracy": round(
            float(sklearn["accuracy_score"](test_labels, predictions)), 4
        ),
        "macro_f1": round(
            float(
                sklearn["f1_score"](
                    test_labels,
                    predictions,
                    average="macro",
                    labels=sorted(set(labels)),
                    zero_division=0,
                )
            ),
            4,
        ),
        "train_samples": len(train_texts),
        "test_samples": len(test_texts),
    }

    return ClassifierBundle(
        pipeline=pipeline,
        labels=tuple(str(label) for label in pipeline.classes_),
        trained_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        support=dict(readiness.support.verified),
        metrics=metrics,
    )


def save_classifier(bundle: ClassifierBundle, path: str | Path) -> Path:
    """Serialise a trained classifier bundle to disk using joblib."""
    try:
        import joblib
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ClassifierDependencyError(
            "Install joblib before saving a classifier: pip install joblib"
        ) from exc

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(bundle, target)
    return target


def load_classifier(path: str | Path) -> ClassifierBundle:
    """Load and validate a serialised classifier bundle from disk using joblib."""
    try:
        import joblib
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise ClassifierDependencyError(
            "Install joblib before loading a classifier: pip install joblib"
        ) from exc

    try:
        bundle = joblib.load(Path(path))
    except Exception as exc:
        raise ClassifierError(
            f"The classifier model could not be loaded ({type(exc).__name__})."
        ) from exc

    if not isinstance(bundle, ClassifierBundle):
        raise ClassifierError("The classifier model file has an unexpected format.")
    return bundle
