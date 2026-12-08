"""Deterministic document-type baseline.

Statistical training is blocked on labelled samples: no class currently has the
30 verified documents needed to train and evaluate a classifier honestly. This
module implements the rules baseline described in the plan. It uses keywords and
simple layout signals, returns ``unknown`` when the evidence is weak or
conflicting, and never persists document text. The gated model path lives in
``services/classifier.py``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable, Sequence

from schemas import DocumentType

CONTENT_DOCUMENT_TYPES: tuple[str, ...] = (
    "receipt",
    "invoice",
    "evaluation_sheet",
    "prescription",
    "form",
)
DOCUMENT_TYPES: tuple[str, ...] = (*CONTENT_DOCUMENT_TYPES, "unknown")

MIN_LABELLED_SAMPLES = 30
MIN_UNKNOWN_SAMPLES = 20

DEFAULT_CONFIDENCE_THRESHOLD = 0.55
MIN_EVIDENCE = 2.5
CONFLICT_RATIO = 0.4
CONFLICT_MIN_SECOND = 3.0


@dataclass(frozen=True)
class _Signal:
    phrase: str
    weight: float
    pattern: re.Pattern[str]


def _phrase_pattern(phrase: str) -> re.Pattern[str]:
    # A plain \b is unreliable for phrases that end in punctuation (for
    # example "dr."), so use explicit non-alphanumeric boundaries instead.
    return re.compile(
        r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])",
        re.IGNORECASE,
    )


def _signals(*items: tuple[str, float]) -> tuple[_Signal, ...]:
    return tuple(_Signal(phrase, weight, _phrase_pattern(phrase)) for phrase, weight in items)


_KEYWORD_SIGNALS: dict[str, tuple[_Signal, ...]] = {
    "invoice": _signals(
        ("tax invoice", 3.0),
        ("invoice date", 2.0),
        ("invoice no", 1.8),
        ("invoice number", 1.8),
        ("invoice", 1.8),
        ("bill to", 1.8),
        ("billed to", 1.6),
        ("purchase order", 1.6),
        ("amount due", 1.5),
        ("payment due", 1.4),
        ("due date", 1.2),
        ("subtotal", 1.0),
        ("sub total", 1.0),
        ("vat", 0.8),
        ("gst", 0.8),
        ("remit", 0.8),
    ),
    "receipt": _signals(
        ("sales receipt", 3.2),
        ("receipt", 2.4),
        ("cashier", 1.6),
        ("tendered", 1.4),
        ("change due", 1.2),
        ("thank you", 0.9),
        ("cash", 0.7),
        ("paid", 0.6),
    ),
    "evaluation_sheet": _signals(
        ("marksheet", 3.6),
        ("mark sheet", 3.6),
        ("marks statement", 3.2),
        ("marks obtained", 2.6),
        ("max marks", 2.4),
        ("maximum marks", 2.4),
        ("subject code", 2.0),
        ("marks", 1.2),
        ("grade", 1.0),
        ("semester", 1.0),
        ("examination", 0.9),
        ("result", 0.6),
    ),
    "prescription": _signals(
        ("prescription", 3.6),
        ("rx", 2.4),
        ("tablet", 1.8),
        ("capsule", 1.8),
        ("syrup", 1.5),
        ("dosage", 1.4),
        ("dose", 1.2),
        ("twice daily", 1.4),
        ("once daily", 1.4),
        ("three times daily", 1.4),
        ("mg", 0.8),
        ("diagnosis", 1.2),
        ("patient", 0.8),
        ("doctor", 0.8),
        ("clinic", 0.8),
    ),
    "form": _signals(
        ("application form", 3.2),
        ("application", 1.4),
        ("please fill", 1.6),
        ("signature", 1.4),
        ("date of birth", 1.4),
        ("dob", 1.2),
        ("name", 0.45),
        ("address", 0.5),
        ("phone", 0.4),
        ("email", 0.4),
        ("course", 0.8),
        ("roll number", 0.9),
        ("roll no", 0.9),
        ("roll", 0.8),
        ("form", 0.7),
    ),
    "unknown": _signals(
        ("mixed document", 3.0),
        ("attendance sheet", 2.6),
        ("attendance", 2.2),
        ("present", 0.5),
        ("absent", 0.5),
    ),
}


def _normalise_text(text: str) -> str:
    return " ".join((text or "").split())


def _header_text(headers: Iterable[str]) -> str:
    return _normalise_text(" ".join(headers)).casefold()


def score_document(text: str, headers: Iterable[str] = ()) -> dict[str, float]:
    """Return raw evidence per type. Exposed for tests and diagnostics."""
    haystack = _normalise_text(text)
    header_text = _header_text(headers)
    scores = {label: 0.0 for label in DOCUMENT_TYPES}

    for label, signals in _KEYWORD_SIGNALS.items():
        for signal in signals:
            occurrences = min(len(signal.pattern.findall(haystack)), 2)
            scores[label] += signal.weight * occurrences
        for signal in signals:
            if signal.phrase in header_text:
                scores[label] += signal.weight * 0.5

    # Table-shape signals complement the words that appear inside headers.
    invoice_headers = {"item", "description", "particular"}
    quantity_headers = {"quantity", "qty"}
    amount_headers = {"amount", "total", "price", "value"}
    if (
        any(token in header_text for token in invoice_headers)
        and any(token in header_text for token in quantity_headers)
        and any(token in header_text for token in amount_headers)
    ):
        scores["invoice"] += 2.0

    if "subject" in header_text and (
        ("max" in header_text and "marks" in header_text)
        or "obtained" in header_text
    ):
        scores["evaluation_sheet"] += 3.0

    # Forms often contain dotted or colon-terminated labels rather than tables.
    colon_labels = len(re.findall(r"(?m)^[^\n:]{2,40}:\s*\S", text or ""))
    underscore_runs = len(re.findall(r"_{3,}", text or ""))
    checkbox_marks = len(re.findall(r"[\[\]☐☑]", text or ""))
    scores["form"] += min(colon_labels, 3) * 0.35
    scores["form"] += min(underscore_runs, 3) * 0.3
    scores["form"] += min(checkbox_marks, 3) * 0.2

    return {label: round(value, 4) for label, value in scores.items()}


def classify_text(
    text: str,
    headers: Iterable[str] = (),
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> DocumentType:
    """Classify already-extracted text, returning a contract ``DocumentType``."""
    scores = score_document(text, headers)
    content_scores = {
        label: scores[label] for label in CONTENT_DOCUMENT_TYPES
    }
    best_label, best_score = max(
        content_scores.items(),
        key=lambda item: (item[1], -CONTENT_DOCUMENT_TYPES.index(item[0])),
    )
    ordered = sorted(content_scores.values(), reverse=True)
    second_score = ordered[1] if len(ordered) > 1 else 0.0
    unknown_score = scores["unknown"]

    if best_score < MIN_EVIDENCE:
        return DocumentType()
    if unknown_score >= max(MIN_EVIDENCE, best_score * CONFLICT_RATIO):
        return DocumentType()

    # A document that looks like two different supported types is not safe to
    # auto-classify. This is intentional: unknown routes to manual schema mode.
    if second_score >= CONFLICT_MIN_SECOND and second_score + 1e-9 >= best_score * CONFLICT_RATIO:
        return DocumentType()

    confidence = best_score / (best_score + max(second_score, 0.0) + 1.0)
    if confidence < confidence_threshold:
        return DocumentType()

    return DocumentType(
        label=best_label,
        confidence=round(min(0.99, max(0.0, confidence)), 4),
    )


def classify_pages(
    pages: Sequence[object],
    confidence_threshold: float = DEFAULT_CONFIDENCE_THRESHOLD,
) -> DocumentType:
    """Classify a list of ``PageResult``-like objects.

    Only ``text`` and ``tables[].headers`` are read, so this works with the
    Pydantic contract and with lightweight objects in tests.
    """
    text_parts: list[str] = []
    headers: list[str] = []
    for page in pages:
        text_parts.append(str(getattr(page, "text", "") or ""))
        for table in getattr(page, "tables", ()) or ():
            headers.extend(str(header) for header in getattr(table, "headers", ()) or ())
    return classify_text(
        "\n".join(text_parts),
        headers,
        confidence_threshold=confidence_threshold,
    )
