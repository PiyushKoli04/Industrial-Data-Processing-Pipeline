from __future__ import annotations

from services.evaluation import (
    build_classification_metrics,
    compare_fields,
    edit_distance,
    field_metrics,
    scalar_matches,
    table_metrics,
    text_metrics,
)
from services.labels import DocumentLabel, ExpectedTable


def label(
    path: str,
    document_type: str,
    verified: bool = False,
    **kwargs,
) -> DocumentLabel:
    return DocumentLabel(
        path=path,
        document_type=document_type,
        verified=verified,
        **kwargs,
    )


def test_under_sampled_classes_are_not_supported():
    labels = [
        label("a.png", "receipt", True),
        label("b.png", "receipt", True),
        label("c.png", "invoice", True),
        label("d.png", "unknown", True),
    ]
    report = build_classification_metrics(
        labels,
        ["receipt", "receipt", "invoice", "unknown"],
        min_samples=2,
        min_unknown=1,
    )
    by_label = {metric.label: metric for metric in report.per_class}
    assert by_label["receipt"].supported is True
    assert by_label["invoice"].supported is False
    assert by_label["unknown"].supported is True
    assert report.macro_f1_classes == ["receipt"]
    assert report.macro_f1 == 1.0
    assert report.accuracy == 1.0
    assert report.verified_accuracy == 1.0
    assert report.unknown_recall == 1.0
    assert report.content_false_unknown == 0.0
    assert report.provisional is False


def test_no_supported_classes_means_no_macro_f1():
    labels = [label("a.png", "receipt"), label("b.png", "invoice")]
    report = build_classification_metrics(
        labels,
        ["receipt", "invoice"],
        min_samples=30,
        min_unknown=20,
    )
    assert report.macro_f1 is None
    assert report.macro_f1_classes == []
    assert report.provisional is True
    assert report.accuracy == 1.0
    assert report.verified_accuracy is None


def test_confusion_matrix_counts_predictions():
    labels = [label("a.png", "receipt", True), label("b.png", "form", True)]
    report = build_classification_metrics(
        labels,
        ["form", "form"],
        min_samples=1,
        min_unknown=1,
    )
    assert report.confusion["receipt"]["form"] == 1
    assert report.confusion["form"]["form"] == 1
    assert report.content_false_unknown == 0.0


def test_scalar_matches_numbers_but_not_identifier_text():
    assert scalar_matches(99.5, "99.50") is True
    assert scalar_matches("0012", "12") is False
    assert scalar_matches("2026-12-04", "2026-12-04") is True
    assert scalar_matches(True, "yes") is True
    assert scalar_matches(None, "anything") is False


def test_compare_fields_returns_missing_counts():
    matched, total = compare_fields(
        {"total": 99.5, "invoice_no": "0012"},
        {"total": "99.50", "invoice_no": "12"},
    )
    assert matched == 1
    assert total == 2


def test_field_metrics_ignores_documents_without_expectations():
    labels = [
        label("a.png", "receipt", fields={"total": 99.5}),
        label("b.png", "receipt"),
    ]
    metrics = field_metrics(labels, [{"total": 99.5}, {}])
    assert metrics.documents == 1
    assert metrics.matched == 1
    assert metrics.total == 1
    assert metrics.accuracy == 1.0


def test_edit_distance_and_text_metrics():
    assert edit_distance("kitten", "sitting") == 3
    labels = [label("a.png", "receipt", text="hello world")]
    metrics = text_metrics(labels, ["hello word"])
    assert metrics.documents == 1
    assert metrics.character_errors == 1
    assert metrics.word_errors == 1
    assert metrics.cer == round(1 / 11, 4)
    assert metrics.wer == 0.5


def test_text_metrics_without_reference_text_is_not_evaluated():
    labels = [label("a.png", "receipt")]
    metrics = text_metrics(labels, ["anything"])
    assert metrics.documents == 0
    assert metrics.cer is None
    assert metrics.wer is None


def test_table_metrics_compares_expected_cells_positionally():
    expected = ExpectedTable(
        headers=["Item", "Total"],
        rows=[["Notebook", "40.00"]],
    )
    labels = [label("a.png", "invoice", tables=[expected])]
    metrics = table_metrics(
        labels,
        [[{"headers": ["Item", "Total"], "rows": [["Notebook", "40.00"]]}]],
    )
    assert metrics.documents == 1
    assert metrics.matched == 4
    assert metrics.total == 4
    assert metrics.accuracy == 1.0


def test_table_metrics_counts_missing_cells():
    expected = ExpectedTable(
        headers=["Item", "Total"],
        rows=[["Notebook", "40.00"]],
    )
    labels = [label("a.png", "invoice", tables=[expected])]
    metrics = table_metrics(labels, [[{"headers": ["Item"], "rows": [["Notebook"]]}]])
    assert metrics.matched == 2
    assert metrics.total == 4
    assert metrics.accuracy == 0.5
