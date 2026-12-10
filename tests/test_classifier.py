from __future__ import annotations

import pytest

from adapters.offline_adapter import OfflineAdapter
from schemas import DocumentType, PageResult
from services.classification import DOCUMENT_TYPES
from services.classifier import (
    ClassifierBundle,
    ClassifierError,
    ClassifierGateError,
    check_training_readiness,
    load_classifier,
    save_classifier,
    train_classifier,
)
from services.labels import DocumentLabel


def _document_type(app, pages):
    """Expose the adapter's classifier helper to these legacy tests."""
    return OfflineAdapter(app.config)._document_type(pages)


class FakePipeline:
    def __init__(self, classes: list[str], probabilities: list[float]):
        self.classes_ = classes
        self._probabilities = probabilities

    def predict_proba(self, texts):
        return [self._probabilities for _ in texts]


def label(path: str, document_type: str, verified: bool = True) -> DocumentLabel:
    return DocumentLabel(
        path=path,
        document_type=document_type,
        verified=verified,
        source="synthetic",
    )


def ready_labels() -> list[DocumentLabel]:
    labels: list[DocumentLabel] = []
    for document_type in DOCUMENT_TYPES:
        count = 20 if document_type == "unknown" else 30
        labels.extend(
            label(f"fixtures/{document_type}-{index}.png", document_type)
            for index in range(count)
        )
    return labels


def test_readiness_reports_every_class_below_the_gate():
    labels = [
        label("fixtures/a.png", "invoice", verified=False),
        label("fixtures/b.png", "receipt", verified=False),
    ]

    readiness = check_training_readiness(labels)

    assert readiness.ready is False
    assert len(readiness.blockers) == len(DOCUMENT_TYPES)
    assert readiness.support.verified["invoice"] == 0
    assert readiness.support.total["invoice"] == 1
    assert "invoice: 0/30 verified" in " ".join(readiness.blockers)


def test_readiness_passes_at_the_exact_gate_counts():
    readiness = check_training_readiness(ready_labels())

    assert readiness.ready is True
    assert readiness.blockers == ()
    assert readiness.support.verified_count == 170
    assert readiness.support.verified["unknown"] == 20


def test_training_refuses_before_touching_sklearn():
    readiness = check_training_readiness([label("fixtures/a.png", "invoice", False)])

    with pytest.raises(ClassifierGateError, match="Training refused"):
        train_classifier([("tax invoice total 10", "invoice")], readiness)


def test_training_rejects_blank_text_after_the_gate():
    readiness = check_training_readiness(ready_labels())

    with pytest.raises(ClassifierError, match="usable text"):
        train_classifier([("", "invoice")], readiness)


def test_training_rejects_a_single_type_after_the_gate():
    readiness = check_training_readiness(ready_labels())

    with pytest.raises(ClassifierError, match="two document types"):
        train_classifier([("invoice one", "invoice"), ("invoice two", "invoice")], readiness)


def test_training_refuses_samples_that_do_not_cover_the_gate():
    readiness = check_training_readiness(ready_labels())
    samples = [
        (f"invoice sample {index}", "invoice") for index in range(30)
    ] + [
        (f"receipt sample {index}", "receipt") for index in range(30)
    ]

    with pytest.raises(ClassifierGateError, match="samples do not cover"):
        train_classifier(samples, readiness)


def test_bundle_returns_a_supported_type_above_the_threshold():
    bundle = ClassifierBundle(
        pipeline=FakePipeline(["invoice", "receipt", "unknown"], [0.92, 0.05, 0.03]),
        labels=("invoice", "receipt", "unknown"),
        trained_at="2026-12-07T00:00:00+00:00",
    )

    prediction = bundle.predict("tax invoice", threshold=0.55)

    assert prediction == DocumentType(label="invoice", confidence=0.92)


def test_bundle_gates_low_confidence_and_unknown_predictions():
    low_confidence = ClassifierBundle(
        pipeline=FakePipeline(["invoice", "receipt"], [0.54, 0.46]),
        labels=("invoice", "receipt"),
        trained_at="2026-12-07T00:00:00+00:00",
    )
    unknown = ClassifierBundle(
        pipeline=FakePipeline(["invoice", "unknown"], [0.2, 0.8]),
        labels=("invoice", "unknown"),
        trained_at="2026-12-07T00:00:00+00:00",
    )

    assert low_confidence.predict("ambiguous", threshold=0.55).label == "unknown"
    assert unknown.predict("unrecognised", threshold=0.55).label == "unknown"


def test_bundle_rejects_a_probability_shape_mismatch():
    bundle = ClassifierBundle(
        pipeline=FakePipeline(["invoice", "receipt"], [0.9]),
        labels=("invoice", "receipt"),
        trained_at="2026-12-07T00:00:00+00:00",
    )

    with pytest.raises(ClassifierError, match="probability shape"):
        bundle.predict("invoice")


class FakeBundle:
    def __init__(self, label: str):
        self.label = label

    def predict(self, text: str, threshold: float) -> DocumentType:
        return DocumentType(label=self.label, confidence=0.9)


def _embedded_invoice_page() -> PageResult:
    return PageResult(
        page_number=1,
        width=600,
        height=800,
        text="Tax invoice total 120.00",
    )


def test_runner_uses_the_configured_model_when_it_returns_a_supported_type(app, monkeypatch):
    app.config["CLASSIFIER_MODEL_PATH"] = "fake.joblib"
    app.config["CLASSIFICATION_CONFIDENCE_THRESHOLD"] = 0.55
    monkeypatch.setattr(
        "adapters.offline_adapter.load_classifier",
        lambda path: FakeBundle("receipt"),
    )

    prediction = _document_type(app, [_embedded_invoice_page()])

    assert prediction.label == "receipt"


def test_runner_falls_back_to_rules_when_the_model_returns_unknown(app, monkeypatch):
    app.config["CLASSIFIER_MODEL_PATH"] = "fake.joblib"
    app.config["CLASSIFICATION_CONFIDENCE_THRESHOLD"] = 0.55
    monkeypatch.setattr(
        "adapters.offline_adapter.load_classifier",
        lambda path: FakeBundle("unknown"),
    )

    prediction = _document_type(app, [_embedded_invoice_page()])

    assert prediction.label == "invoice"


def test_runner_falls_back_to_rules_when_the_model_cannot_load(app, monkeypatch):
    app.config["CLASSIFIER_MODEL_PATH"] = "missing.joblib"
    app.config["CLASSIFICATION_CONFIDENCE_THRESHOLD"] = 0.55

    def fail(path: str):
        raise ClassifierError("missing")

    monkeypatch.setattr("adapters.offline_adapter.load_classifier", fail)

    prediction = _document_type(app, [_embedded_invoice_page()])

    assert prediction.label == "invoice"


def test_bundle_roundtrips_through_joblib(tmp_path):
    bundle = ClassifierBundle(
        pipeline=FakePipeline(["receipt", "invoice"], [0.88, 0.12]),
        labels=("receipt", "invoice"),
        trained_at="2026-12-07T00:00:00+00:00",
        support={"receipt": 30, "invoice": 30},
        metrics={"accuracy": 0.9},
    )

    path = save_classifier(bundle, tmp_path / "model.joblib")
    loaded = load_classifier(path)

    assert loaded.predict("receipt total 10").label == "receipt"
    assert loaded.metrics["accuracy"] == 0.9


def test_load_classifier_rejects_an_invalid_file(tmp_path):
    path = tmp_path / "not-a-model.joblib"
    path.write_text("not a model", encoding="utf-8")

    with pytest.raises(ClassifierError, match="could not be loaded"):
        load_classifier(path)
