"""Missing, invalid, low-confidence and conflicting field detection.

This module reads the fields that the existing extraction pipeline already
produced. It never re-runs OCR and never invents values. Type and date
normalization reuse ``services.validation`` so the ML layer and the review
workspace agree on what a valid value looks like.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from schemas import DocumentResult, FieldValue, PageResult
from services.validation import CoercionError, normalise_field_value

from .field_schema import DocumentFieldSchema, FieldSpec
from .schemas import MissingField


def _is_empty(value: Any) -> bool:
    """Return True when a value is None or a blank string."""
    return value is None or (isinstance(value, str) and not value.strip())


def _display_value(field_value: FieldValue) -> Any:
    """Return the first non-empty parsed or raw value for display."""
    if not _is_empty(field_value.value):
        return field_value.value
    if not _is_empty(field_value.raw_value):
        return field_value.raw_value
    return None


def _normalise_observation(
    field_value: FieldValue,
    spec: FieldSpec,
) -> tuple[Any, str | None]:
    """Return a normalized value or ``(None, reason)`` for an invalid value."""

    last_error: str | None = None
    for candidate in (field_value.value, field_value.raw_value):
        if _is_empty(candidate):
            continue
        try:
            value = normalise_field_value(candidate, spec.data_type)
        except CoercionError as exc:
            last_error = str(exc)
            continue
        if _is_empty(value):
            continue
        if spec.pattern_re is not None and spec.pattern_re.fullmatch(str(value)) is None:
            last_error = f"'{value}' does not match the expected format."
            continue
        return value, None
    return None, last_error


def _value_key(value: Any) -> str:
    """Return a canonical comparison key for detecting conflicting field values."""
    if isinstance(value, str):
        return value.strip().casefold()
    return repr(value)


def _observations(
    pages: Sequence[PageResult],
    spec: FieldSpec,
) -> list[tuple[int, FieldValue]]:
    """Collect all extracted field observations matching a field spec across pages."""
    found: list[tuple[int, FieldValue]] = []
    for page in pages:
        for field_value in page.fields:
            if spec.matches_key(field_value.key):
                found.append((page.page_number, field_value))
    return found


def _missing_message(spec: FieldSpec) -> str:
    """Build the default message for a missing required or optional field."""
    return (
        "Required field is not present."
        if spec.required
        else "Optional field is not present."
    )


def detect_missing_fields(
    result: DocumentResult,
    schema: DocumentFieldSchema | None,
    *,
    low_confidence_threshold: float = 0.75,
) -> list[MissingField]:
    """Compare extracted fields with the document type's field schema."""

    if schema is None:
        return []

    issues: list[MissingField] = []
    for spec in schema.fields:
        observations = _observations(result.pages, spec)
        if not observations:
            issues.append(
                MissingField(
                    field=spec.key,
                    status="missing" if spec.required else "optional",
                    required=spec.required,
                    message=_missing_message(spec),
                )
            )
            continue

        valid: list[tuple[int, FieldValue, Any]] = []
        invalid: list[tuple[int, FieldValue, str]] = []
        for page_number, field_value in observations:
            value, error = _normalise_observation(field_value, spec)
            if value is None:
                invalid.append(
                    (page_number, field_value, error or "The value is empty.")
                )
            else:
                valid.append((page_number, field_value, value))

        if not valid:
            has_non_empty_value = any(
                not _is_empty(_display_value(field_value))
                for _, field_value in observations
            )
            if not has_non_empty_value:
                issues.append(
                    MissingField(
                        field=spec.key,
                        status="missing" if spec.required else "optional",
                        required=spec.required,
                        message=_missing_message(spec),
                    )
                )
                continue

            page_number, field_value, error = max(
                invalid,
                key=lambda item: (item[1].confidence, -item[0]),
            )
            issues.append(
                MissingField(
                    field=spec.key,
                    status="invalid_format",
                    required=spec.required,
                    current_value=_display_value(field_value),
                    confidence=field_value.confidence,
                    page=page_number,
                    message=error,
                )
            )
            continue

        distinct: dict[str, list[tuple[int, FieldValue, Any]]] = {}
        for item in valid:
            distinct.setdefault(_value_key(item[2]), []).append(item)

        if len(distinct) > 1:
            page_number, field_value, value = max(
                valid,
                key=lambda item: (item[1].confidence, -item[0]),
            )
            issues.append(
                MissingField(
                    field=spec.key,
                    status="incorrectly_extracted",
                    required=spec.required,
                    current_value=value,
                    confidence=field_value.confidence,
                    page=page_number,
                    message="Conflicting values were found across pages.",
                )
            )
            continue

        page_number, field_value, value = max(
            valid,
            key=lambda item: (item[1].confidence, -item[0]),
        )
        if field_value.confidence < low_confidence_threshold:
            issues.append(
                MissingField(
                    field=spec.key,
                    status="low_confidence",
                    required=spec.required,
                    current_value=value,
                    confidence=field_value.confidence,
                    page=page_number,
                    message=(
                        f"Confidence {round(field_value.confidence * 100)}% is "
                        "below the review threshold."
                    ),
                )
            )

    return issues
