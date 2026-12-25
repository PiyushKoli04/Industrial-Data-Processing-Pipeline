"""Safe correction suggestions.

Every suggestion must be traceable to OCR words on one of the document's pages
or to an explicitly verified database record. There is no generative filling
and no automatic application: all corrections are returned with
``approval_status="pending"``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from schemas import DocumentResult, PageResult, Word
from services.layout import TextLine, group_lines
from services.validation import CoercionError, normalise_field_value
from services.verified_records import VerifiedRecord

from .field_schema import DocumentFieldSchema, FieldSpec
from .schemas import Correction, MissingField

logger = logging.getLogger(__name__)

MIN_CORRECTION_CONFIDENCE = 0.50
MAX_CANDIDATE_LENGTH = 160


class VerifiedRecordProvider(Protocol):
    def find(self, document_type: str, field_key: str) -> Sequence[VerifiedRecord]:
        """Look up verified reference records matching a document type and field key."""
        ...


@dataclass(frozen=True)
class Candidate:
    value: str | int | float | bool
    raw_text: str
    page: int | None
    confidence: float
    source: str
    reason: str
    source_text: str | None = None


def _is_empty(value: Any) -> bool:
    """Return True when a value is None or a blank string."""
    return value is None or (isinstance(value, str) and not value.strip())


def _token(value: str) -> str:
    """Lowercase a token and strip leading and trailing punctuation."""
    return re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", str(value).lower())


def _line_tokens(line: TextLine) -> list[str]:
    """Convert all words in a text line to normalized tokens."""
    return [_token(word.text) for word in line.words]


def _alias_entries(spec: FieldSpec) -> list[tuple[tuple[str, ...], str]]:
    """Build tokenized label aliases for a field, sorted longest first."""
    aliases: list[str] = [spec.label, spec.key.replace("_", " "), *spec.aliases]
    entries: list[tuple[tuple[str, ...], str]] = []
    seen: set[tuple[str, ...]] = set()
    for alias in aliases:
        tokens = tuple(token for token in (_token(part) for part in alias.split()) if token)
        if not tokens or tokens in seen:
            continue
        seen.add(tokens)
        entries.append((tokens, alias))
    entries.sort(key=lambda item: len(item[0]), reverse=True)
    return entries


def _all_alias_entries(
    schema: DocumentFieldSchema | None,
) -> list[tuple[tuple[str, ...], str]]:
    """Collect deduplicated tokenized aliases across every field in a schema."""
    if schema is None:
        return []
    entries: list[tuple[tuple[str, ...], str]] = []
    seen: set[tuple[str, ...]] = set()
    for spec in schema.fields:
        for tokens, alias in _alias_entries(spec):
            if tokens in seen:
                continue
            seen.add(tokens)
            entries.append((tokens, alias))
    entries.sort(key=lambda item: len(item[0]), reverse=True)
    return entries


def _match_alias(
    line: TextLine,
    entries: Sequence[tuple[tuple[str, ...], str]],
) -> tuple[int, int] | None:
    """Return the token span of the best matching label alias on a line."""
    tokens = _line_tokens(line)
    best: tuple[int, int, int, int] | None = None
    for alias_tokens, _alias in entries:
        length = len(alias_tokens)
        if length == 0 or length > len(tokens):
            continue
        for start in range(len(tokens) - length + 1):
            if tuple(tokens[start : start + length]) != alias_tokens:
                continue
            # Single words such as "total" or "date" are only treated as a
            # label when they begin the line. This avoids matching values.
            if length == 1 and start != 0:
                continue
            candidate = (length, -start, start, start + length)
            if best is None or candidate[:2] > best[:2]:
                best = candidate
            break
    if best is None:
        return None
    return best[2], best[3]


def _clean_value(text: str) -> str:
    """Collapse internal whitespace and trim surrounding separator characters."""
    return " ".join(text.split()).strip().strip(":;-–—|")


def _value_below(
    index: int,
    lines: Sequence[TextLine],
    label_line: TextLine,
    other_entries: Sequence[tuple[tuple[str, ...], str]],
) -> TextLine | None:
    """Find the closest non-label line overlapping horizontally beneath a label."""
    label_box = label_line.bbox
    label_height = max(1.0, label_box[3] - label_box[1])
    for candidate in lines[index + 1 : index + 4]:
        gap = candidate.bbox[1] - label_box[3]
        if gap > max(label_height * 2.4, 90):
            break
        if _match_alias(candidate, other_entries) is not None:
            continue
        horizontal_overlap = min(label_box[2], candidate.bbox[2]) - max(
            label_box[0], candidate.bbox[0]
        )
        if horizontal_overlap > 0:
            return candidate
    return None


def _validate_candidate(spec: FieldSpec, raw_text: str) -> Any:
    """Normalize and regex-check a raw candidate string against a field spec."""
    if _is_empty(raw_text):
        return None
    try:
        value = normalise_field_value(raw_text, spec.data_type)
    except CoercionError:
        return None
    if _is_empty(value):
        return None
    if spec.pattern_re is not None and spec.pattern_re.fullmatch(str(value)) is None:
        return None
    return value


def _candidate_from_words(
    page: PageResult,
    label_words: Sequence[Word],
    value_words: Sequence[Word],
    spec: FieldSpec,
    *,
    source: str,
    reason: str,
    factor: float = 0.9,
    raw_override: str | None = None,
) -> Candidate | None:
    """Build a validated correction candidate from OCR label and value words."""
    raw_text = raw_override if raw_override is not None else _clean_value(
        " ".join(word.text for word in value_words)
    )
    if not raw_text or len(raw_text) > MAX_CANDIDATE_LENGTH:
        return None
    value = _validate_candidate(spec, raw_text)
    if value is None:
        return None

    confidences = [word.confidence for word in label_words]
    confidences.extend(word.confidence for word in value_words)
    confidence = min(confidences) if confidences else 0.0
    confidence = max(0.0, min(1.0, confidence * factor))
    return Candidate(
        value=value,
        raw_text=raw_text,
        page=page.page_number,
        confidence=confidence,
        source=source,
        reason=reason,
        source_text=raw_text,
    )


def _context_candidates(
    pages: Sequence[PageResult],
    spec: FieldSpec,
    other_entries: Sequence[tuple[tuple[str, ...], str]],
) -> list[Candidate]:
    """Extract candidates found near matching labels or matching the field pattern."""
    entries = _alias_entries(spec)
    candidates: list[Candidate] = []

    for page in pages:
        lines = group_lines(page.words)
        if not lines:
            continue
        for index, line in enumerate(lines):
            match = _match_alias(line, entries)
            if match is None:
                continue
            start, end = match
            label_words = list(line.words[start:end])
            value_words = list(line.words[end:])
            if not value_words:
                below = _value_below(index, lines, line, other_entries)
                if below is not None:
                    value_words = list(below.words)
            if not value_words:
                continue
            candidate = _candidate_from_words(
                page,
                label_words,
                value_words,
                spec,
                source=f"page:{page.page_number}",
                reason=(
                    f"Found next to the '{spec.label}' label on "
                    f"page {page.page_number}."
                ),
            )
            if candidate is not None:
                candidates.append(candidate)

        if spec.context_scan and spec.pattern_re is not None:
            for line in lines:
                for word in line.words:
                    raw = word.text.strip().strip(".,;:")
                    if not raw or spec.pattern_re.fullmatch(raw) is None:
                        continue
                    candidate = _candidate_from_words(
                        page,
                        [word],
                        [word],
                        spec,
                        source=f"page:{page.page_number}",
                        reason=(
                            f"A value matching the '{spec.label}' format "
                            f"appears on page {page.page_number}."
                        ),
                        factor=0.8,
                        raw_override=raw,
                    )
                    if candidate is not None:
                        candidates.append(candidate)

    return candidates


def _existing_candidates(
    pages: Sequence[PageResult],
    spec: FieldSpec,
) -> list[Candidate]:
    """Collect valid candidates from fields already extracted on document pages."""
    candidates: list[Candidate] = []
    for page in pages:
        for field_value in page.fields:
            if not spec.matches_key(field_value.key):
                continue
            value: Any = None
            raw_text: str | None = None
            for candidate in (field_value.value, field_value.raw_value):
                if _is_empty(candidate):
                    continue
                validated = _validate_candidate(spec, str(candidate))
                if validated is not None:
                    value = validated
                    raw_text = str(candidate)
                    break
            if value is None:
                continue
            candidates.append(
                Candidate(
                    value=value,
                    raw_text=raw_text or str(value),
                    page=page.page_number,
                    confidence=field_value.confidence,
                    source=f"page:{page.page_number}",
                    reason=f"Existing extracted value on page {page.page_number}.",
                    source_text=raw_text,
                )
            )
    return candidates


def _verified_candidates(
    provider: VerifiedRecordProvider | None,
    document_type: str,
    spec: FieldSpec,
) -> list[Candidate]:
    """Fetch and validate candidates from the optional verified-records provider."""
    if provider is None:
        return []
    try:
        records = provider.find(document_type, spec.key)
    except Exception as exc:  # noqa: BLE001 - optional source must not fail
        logger.warning(
            "Verified-record lookup failed for %s/%s (%s).",
            document_type,
            spec.key,
            type(exc).__name__,
        )
        return []

    candidates: list[Candidate] = []
    for record in records:
        raw = str(record.value)
        value = _validate_candidate(spec, raw)
        if value is None:
            continue
        candidates.append(
            Candidate(
                value=value,
                raw_text=raw,
                page=None,
                confidence=0.99,
                source=f"verified_record:{record.id}",
                reason=(
                    f"Found in verified records for "
                    f"{document_type}/{spec.key}."
                ),
                source_text=raw,
            )
        )
    return candidates


def _value_key(value: Any) -> str:
    """Return a canonical comparison key for deduplicating candidate values."""
    if isinstance(value, str):
        return value.strip().casefold()
    return repr(value)


def _source_priority(candidate: Candidate) -> int:
    """Rank page-grounded candidates ahead of verified database records."""
    return 2 if candidate.source.startswith("page:") else 1


def _dedupe(candidates: Sequence[Candidate]) -> list[Candidate]:
    """Keep the highest-priority, highest-confidence candidate per distinct value."""
    grouped: dict[str, list[Candidate]] = {}
    for candidate in candidates:
        grouped.setdefault(_value_key(candidate.value), []).append(candidate)

    best: list[Candidate] = []
    for group in grouped.values():
        group.sort(
            key=lambda item: (_source_priority(item), item.confidence),
            reverse=True,
        )
        best.append(group[0])
    return best


def suggest_corrections(
    result: DocumentResult,
    missing_fields: Sequence[MissingField],
    schema: DocumentFieldSchema | None,
    provider: VerifiedRecordProvider | None,
    *,
    document_type: str,
    low_confidence_threshold: float = 0.75,
) -> list[Correction]:
    """Return one safe suggestion per recoverable field, or nothing."""

    if schema is None:
        return []

    specs = {spec.key: spec for spec in schema.fields}
    other_entries = _all_alias_entries(schema)
    corrections: list[Correction] = []

    for missing in missing_fields:
        if missing.status == "optional":
            continue
        spec = specs.get(missing.field)
        if spec is None:
            continue

        current = missing.current_value
        current_key = None if _is_empty(current) else _value_key(current)

        candidates = _dedupe(
            [
                *_existing_candidates(result.pages, spec),
                *_context_candidates(result.pages, spec, other_entries),
                *_verified_candidates(provider, document_type, spec),
            ]
        )
        candidates = [
            candidate
            for candidate in candidates
            if candidate.confidence >= MIN_CORRECTION_CONFIDENCE
        ]
        if current_key is not None:
            candidates = [
                candidate
                for candidate in candidates
                if _value_key(candidate.value) != current_key
            ]
        if missing.status in {"low_confidence", "incorrectly_extracted"}:
            current_confidence = missing.confidence or 0.0
            candidates = [
                candidate
                for candidate in candidates
                if candidate.confidence > current_confidence
            ]

        if not candidates:
            continue

        best = max(
            candidates,
            key=lambda item: (
                _source_priority(item),
                item.confidence,
                -(item.page or 0),
            ),
        )
        reason = best.reason
        if missing.status == "invalid_format":
            reason = f"Replaces a value that failed validation. {reason}"
        elif missing.status == "low_confidence":
            reason = (
                "Replaces a low-confidence value with a higher-confidence "
                f"candidate. {reason}"
            )
        elif missing.status == "incorrectly_extracted":
            reason = f"Resolves conflicting values across pages. {reason}"

        corrections.append(
            Correction(
                field=spec.key,
                original_value=current,
                suggested_value=best.value,
                reason=reason[:500],
                source=best.source,
                source_text=best.source_text,
                confidence=best.confidence,
                approval_status="pending",
                page=best.page,
            )
        )

    return corrections
