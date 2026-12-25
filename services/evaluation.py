"""Metrics used by the Phase 3 evaluation harness.

The functions here are deliberately independent of OCR and the web app so the
same calculations can be unit-tested. Under-sampled classes are never reported
as supported: ``supported`` depends on the number of *verified* labels.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any, Mapping, Sequence

from schemas import OutputSchema
from services.classification import (
    CONTENT_DOCUMENT_TYPES,
    DOCUMENT_TYPES,
    MIN_LABELLED_SAMPLES,
    MIN_UNKNOWN_SAMPLES,
)
from services.labels import DocumentLabel, ExpectedSchemaColumn, ExpectedTable


@dataclass(frozen=True)
class ClassMetrics:
    label: str
    support: int
    verified_support: int
    predicted: int
    true_positive: int
    precision: float | None
    recall: float | None
    f1: float | None
    supported: bool
    required: int

    @property
    def missing_verified(self) -> int:
        """Return how many more verified samples are needed to support this class."""
        return max(0, self.required - self.verified_support)


@dataclass(frozen=True)
class ClassificationMetrics:
    total: int
    verified_total: int
    accuracy: float | None
    verified_accuracy: float | None
    confusion: dict[str, dict[str, int]]
    per_class: list[ClassMetrics]
    macro_f1: float | None
    macro_f1_classes: list[str]
    unknown_recall: float | None
    content_false_unknown: float | None
    provisional: bool

    @property
    def supported_classes(self) -> list[str]:
        """Return the labels whose verified sample count meets the support threshold."""
        return [metric.label for metric in self.per_class if metric.supported]


@dataclass(frozen=True)
class FieldMetrics:
    documents: int
    matched: int
    total: int
    accuracy: float | None


@dataclass(frozen=True)
class TextMetrics:
    documents: int
    characters: int
    character_errors: int
    words: int
    word_errors: int
    cer: float | None
    wer: float | None


@dataclass(frozen=True)
class TableMetrics:
    documents: int
    matched: int
    total: int
    accuracy: float | None


@dataclass(frozen=True)
class SchemaSuggestionMetrics:
    documents: int
    evaluated: int
    valid: int
    accepted: int
    fallbacks: int
    matched_columns: int
    expected_columns: int
    actual_columns: int
    source_header_matches: int
    precision: float | None
    recall: float | None
    validity: float | None
    type_accuracy: float | None
    acceptance: float | None
    provisional: bool


def _ratio(numerator: int, denominator: int) -> float | None:
    """Divide numerator by denominator rounded to 4 decimals, or return None for zero."""
    if denominator == 0:
        return None
    return round(numerator / denominator, 4)


def _safe_f1(precision: float | None, recall: float | None) -> float | None:
    """Compute the F1 score from precision and recall, handling None and zero sums."""
    if precision is None or recall is None:
        return None
    if precision + recall == 0:
        return 0.0
    return round(2 * precision * recall / (precision + recall), 4)


def build_classification_metrics(
    labels: Sequence[DocumentLabel],
    predictions: Sequence[str],
    *,
    min_samples: int = MIN_LABELLED_SAMPLES,
    min_unknown: int = MIN_UNKNOWN_SAMPLES,
) -> ClassificationMetrics:
    """Compute accuracy, confusion matrix, per-class metrics, and macro F1."""
    if len(labels) != len(predictions):
        raise ValueError("labels and predictions must have the same length")

    actual = [label.document_type for label in labels]
    predicted = [prediction if prediction in DOCUMENT_TYPES else "unknown" for prediction in predictions]

    confusion = {
        truth: {guess: 0 for guess in DOCUMENT_TYPES} for truth in DOCUMENT_TYPES
    }
    for truth, guess in zip(actual, predicted):
        confusion[truth][guess] += 1

    correct = sum(1 for truth, guess in zip(actual, predicted) if truth == guess)
    verified_pairs = [
        (truth, guess)
        for label, truth, guess in zip(labels, actual, predicted)
        if label.verified
    ]
    verified_correct = sum(1 for truth, guess in verified_pairs if truth == guess)

    per_class: list[ClassMetrics] = []
    for label in DOCUMENT_TYPES:
        support = sum(1 for truth in actual if truth == label)
        verified_support = sum(
            1 for item, truth in zip(labels, actual) if item.verified and truth == label
        )
        predicted_count = sum(1 for guess in predicted if guess == label)
        true_positive = sum(
            1 for truth, guess in zip(actual, predicted) if truth == label and guess == label
        )
        precision = _ratio(true_positive, predicted_count)
        recall = _ratio(true_positive, support)
        required = min_unknown if label == "unknown" else min_samples
        supported = verified_support >= required
        per_class.append(
            ClassMetrics(
                label=label,
                support=support,
                verified_support=verified_support,
                predicted=predicted_count,
                true_positive=true_positive,
                precision=precision,
                recall=recall,
                f1=_safe_f1(precision, recall),
                supported=supported,
                required=required,
            )
        )

    macro_classes = [
        metric
        for metric in per_class
        if metric.supported
        and metric.label in CONTENT_DOCUMENT_TYPES
        and metric.f1 is not None
    ]
    macro_f1 = (
        round(sum(metric.f1 for metric in macro_classes) / len(macro_classes), 4)
        if macro_classes
        else None
    )

    unknown_metric = next(
        (metric for metric in per_class if metric.label == "unknown"), None
    )
    content_total = sum(1 for truth in actual if truth in CONTENT_DOCUMENT_TYPES)
    content_to_unknown = sum(
        1
        for truth, guess in zip(actual, predicted)
        if truth in CONTENT_DOCUMENT_TYPES and guess == "unknown"
    )

    return ClassificationMetrics(
        total=len(labels),
        verified_total=len(verified_pairs),
        accuracy=_ratio(correct, len(labels)),
        verified_accuracy=_ratio(verified_correct, len(verified_pairs)),
        confusion=confusion,
        per_class=per_class,
        macro_f1=macro_f1,
        macro_f1_classes=[metric.label for metric in macro_classes],
        unknown_recall=unknown_metric.recall if unknown_metric is not None else None,
        content_false_unknown=_ratio(content_to_unknown, content_total),
        provisional=len(verified_pairs) < len(labels),
    )


def _normalise_text(value: str) -> str:
    """Collapse consecutive whitespace into single spaces."""
    return " ".join(value.split())


def scalar_matches(expected: Any, actual: Any) -> bool:
    """Compare an expected label with an extracted value without inventing data."""
    if actual is None:
        return False
    if isinstance(expected, bool):
        if isinstance(actual, bool):
            return expected == actual
        text = str(actual).strip().lower()
        return text in {"true", "1", "yes"} if expected else text in {"false", "0", "no"}
    if isinstance(expected, (int, float)) and not isinstance(expected, bool):
        try:
            return Decimal(str(expected)).normalize() == Decimal(str(actual)).normalize()
        except (InvalidOperation, ValueError):
            return False
    return _normalise_text(str(expected)).casefold() == _normalise_text(
        str(actual)
    ).casefold()


def compare_fields(
    expected: Mapping[str, Any] | None,
    actual: Mapping[str, Any],
) -> tuple[int, int]:
    """Return (matched, expected_total) for explicitly labelled fields."""
    if not expected:
        return 0, 0
    matched = 0
    for key, value in expected.items():
        if key in actual and scalar_matches(value, actual[key]):
            matched += 1
    return matched, len(expected)


def field_metrics(
    labels: Sequence[DocumentLabel],
    actual_fields: Sequence[Mapping[str, Any]],
) -> FieldMetrics:
    """Aggregate exact-match field extraction accuracy across labelled documents."""
    if len(labels) != len(actual_fields):
        raise ValueError("labels and actual_fields must have the same length")
    documents = 0
    matched = 0
    total = 0
    for label, actual in zip(labels, actual_fields):
        document_matched, document_total = compare_fields(label.fields, actual)
        if document_total:
            documents += 1
            matched += document_matched
            total += document_total
    return FieldMetrics(
        documents=documents,
        matched=matched,
        total=total,
        accuracy=_ratio(matched, total),
    )


def edit_distance(left: Sequence[Any], right: Sequence[Any]) -> int:
    """Levenshtein distance with two rows of memory."""
    if len(left) < len(right):
        left, right = right, left
    previous = list(range(len(right) + 1))
    for left_index, left_item in enumerate(left, start=1):
        current = [left_index]
        for right_index, right_item in enumerate(right, start=1):
            insert = current[right_index - 1] + 1
            delete = previous[right_index] + 1
            substitute = previous[right_index - 1] + (left_item != right_item)
            current.append(min(insert, delete, substitute))
        previous = current
    return previous[-1]


def text_metrics(
    labels: Sequence[DocumentLabel],
    actual_texts: Sequence[str],
) -> TextMetrics:
    """Compute aggregate character and word error rates across labelled documents."""
    if len(labels) != len(actual_texts):
        raise ValueError("labels and actual_texts must have the same length")
    documents = 0
    characters = 0
    character_errors = 0
    words = 0
    word_errors = 0
    for label, actual in zip(labels, actual_texts):
        if label.text is None:
            continue
        expected_text = _normalise_text(label.text)
        actual_normalised = _normalise_text(actual)
        if not expected_text:
            continue
        documents += 1
        characters += len(expected_text)
        character_errors += edit_distance(expected_text, actual_normalised)
        expected_words = expected_text.split()
        actual_words = actual_normalised.split()
        words += len(expected_words)
        word_errors += edit_distance(expected_words, actual_words)
    return TextMetrics(
        documents=documents,
        characters=characters,
        character_errors=character_errors,
        words=words,
        word_errors=word_errors,
        cer=_ratio(character_errors, characters),
        wer=_ratio(word_errors, words),
    )


def _table_parts(
    table: ExpectedTable | Mapping[str, Any] | Any,
) -> tuple[list[str], list[list[str]]]:
    """Extract string headers and row cells from an expected or extracted table."""
    if isinstance(table, ExpectedTable):
        headers = list(table.headers)
        rows = [list(row) for row in table.rows]
    elif isinstance(table, Mapping):
        headers = list(table.get("headers", []))
        rows = [list(row) for row in table.get("rows", [])]
    else:
        headers = list(getattr(table, "headers", []) or [])
        rows = [
            [getattr(cell, "text", "") for cell in getattr(row, "cells", [])]
            for row in getattr(table, "rows", []) or []
        ]
    return [str(header) for header in headers], [
        [str(cell) for cell in row] for row in rows
    ]


def table_metrics(
    labels: Sequence[DocumentLabel],
    actual_tables: Sequence[Sequence[Any]],
) -> TableMetrics:
    """Measure header-aligned table cell match accuracy across labelled documents."""
    if len(labels) != len(actual_tables):
        raise ValueError("labels and actual_tables must have the same length")
    documents = 0
    matched = 0
    total = 0
    for label, actual in zip(labels, actual_tables):
        if label.tables is None:
            continue
        documents += 1
        for index, expected_table in enumerate(label.tables):
            expected_headers, expected_rows = _table_parts(expected_table)
            total += len(expected_headers)
            total += sum(len(row) for row in expected_rows)
            if index >= len(actual):
                continue
            actual_headers, actual_rows = _table_parts(actual[index])

            # Align columns by header text so a missing column does not shift
            # every later cell in the comparison.
            actual_index: dict[str, int] = {}
            for header_index, header in enumerate(actual_headers):
                actual_index.setdefault(_normalise_text(header).casefold(), header_index)
            aligned: list[int | None] = []
            for expected_index, header in enumerate(expected_headers):
                key = _normalise_text(header).casefold()
                aligned.append(
                    actual_index.get(key, expected_index if expected_index < len(actual_headers) else None)
                )
            for expected_index, header in enumerate(expected_headers):
                actual_index_for_column = aligned[expected_index]
                if actual_index_for_column is None:
                    continue
                if _normalise_text(header).casefold() == _normalise_text(
                    actual_headers[actual_index_for_column]
                ).casefold():
                    matched += 1

            for row_index, expected_row in enumerate(expected_rows):
                if row_index >= len(actual_rows):
                    continue
                actual_row = actual_rows[row_index]
                for column_index, expected_cell in enumerate(expected_row):
                    if column_index >= len(aligned):
                        continue
                    actual_column = aligned[column_index]
                    if actual_column is None or actual_column >= len(actual_row):
                        continue
                    if _normalise_text(expected_cell).casefold() == _normalise_text(
                        actual_row[actual_column]
                    ).casefold():
                        matched += 1
    return TableMetrics(
        documents=documents,
        matched=matched,
        total=total,
        accuracy=_ratio(matched, total),
    )


SYSTEM_SCHEMA_KEYS = {"source_file", "source_page"}
SchemaSignature = tuple[str, str, tuple[str, str]]


def _expected_schema_signature(column: ExpectedSchemaColumn) -> SchemaSignature:
    """Build a normalised (header, type, source) signature for an expected column."""
    kind, _, reference = column.source.partition(":")
    return (
        _normalise_text(column.header).casefold(),
        column.type,
        ("table_column" if kind == "table" else "field", _normalise_text(reference).casefold()),
    )


def _actual_schema_signature(column: Any) -> SchemaSignature | None:
    """Build a normalised signature for a suggested column, skipping system or blank columns."""
    if column.key in SYSTEM_SCHEMA_KEYS:
        return None
    source = column.source
    header = _normalise_text(column.header).casefold()
    if source.kind == "field":
        return (
            header,
            column.type,
            ("field", _normalise_text(source.field_key or "").casefold()),
        )
    if source.kind == "table_column":
        return (
            header,
            column.type,
            ("table_column", _normalise_text(source.header or "").casefold()),
        )
    if source.kind == "constant":
        return (
            header,
            column.type,
            ("constant", _normalise_text(source.value or "").casefold()),
        )
    return None


def schema_suggestion_metrics(
    labels: Sequence[DocumentLabel],
    schemas: Sequence[OutputSchema | None],
    *,
    fallbacks: Sequence[bool] | None = None,
) -> SchemaSuggestionMetrics:
    """Measure whether schema suggestions match the labelled expected columns.

    A document is accepted as-is only when every expected column is present
    with the same normalised header, type and source, and the suggestion adds
    no extra mapped columns. Blank/system columns are ignored.
    """
    if len(labels) != len(schemas):
        raise ValueError("labels and schemas must have the same length")
    if fallbacks is None:
        fallbacks = [False] * len(labels)
    if len(labels) != len(fallbacks):
        raise ValueError("labels and fallbacks must have the same length")

    evaluated = 0
    valid = 0
    accepted = 0
    fallback_count = 0
    matched_columns = 0
    expected_columns = 0
    actual_columns = 0
    source_header_matches = 0
    type_matches = 0
    provisional = False

    for label, schema, fallback in zip(labels, schemas, fallbacks):
        if not label.schema_columns:
            continue
        evaluated += 1
        fallback_count += 1 if fallback else 0
        if not label.verified:
            provisional = True

        expected_signatures = [
            _expected_schema_signature(column) for column in label.schema_columns
        ]
        expected = Counter(expected_signatures)
        expected_columns += sum(expected.values())

        if schema is None:
            continue
        valid += 1

        actual_signatures = [
            signature
            for sheet in schema.sheets
            for column in sheet.columns
            if (signature := _actual_schema_signature(column)) is not None
        ]
        actual = Counter(actual_signatures)
        actual_columns += sum(actual.values())

        document_matched = sum((expected & actual).values())
        matched_columns += document_matched
        type_matches += document_matched

        expected_pairs = Counter(
            (signature[0], signature[2]) for signature in expected_signatures
        )
        actual_pairs = Counter(
            (signature[0], signature[2]) for signature in actual_signatures
        )
        source_header_matches += sum((expected_pairs & actual_pairs).values())

        if expected == actual:
            accepted += 1

    return SchemaSuggestionMetrics(
        documents=len(labels),
        evaluated=evaluated,
        valid=valid,
        accepted=accepted,
        fallbacks=fallback_count,
        matched_columns=matched_columns,
        expected_columns=expected_columns,
        actual_columns=actual_columns,
        source_header_matches=source_header_matches,
        precision=_ratio(matched_columns, actual_columns),
        recall=_ratio(matched_columns, expected_columns),
        validity=_ratio(valid, evaluated),
        type_accuracy=_ratio(type_matches, source_header_matches),
        acceptance=_ratio(accepted, evaluated),
        provisional=provisional,
    )
