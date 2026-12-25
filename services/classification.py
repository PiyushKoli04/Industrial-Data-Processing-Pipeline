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
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from schemas import DocumentType

CONTENT_DOCUMENT_TYPES: tuple[str, ...] = (
    "receipt",
    "invoice",
    "evaluation_sheet",
    "prescription",
    "form",
)
# Rules-only additions for documents the original five-type baseline did not
# cover. They stay out of CONTENT_DOCUMENT_TYPES so the Phase 3 statistical
# classifier gate and its labelled training set are unchanged; the ML service
# maps rules labels through ml/labels.json.
EXTENDED_DOCUMENT_TYPES: tuple[str, ...] = (
    "financial_statement",
    "data_table",
)
DOCUMENT_TYPES: tuple[str, ...] = (*CONTENT_DOCUMENT_TYPES, "unknown")
SCORED_DOCUMENT_TYPES: tuple[str, ...] = (
    *CONTENT_DOCUMENT_TYPES,
    *EXTENDED_DOCUMENT_TYPES,
    "unknown",
)
# Types that compete in the primary classifier pass. ``data_table`` is a
# generic fallback so order/quantity columns do not veto a clear invoice.
PRIMARY_DOCUMENT_TYPES: tuple[str, ...] = (
    *CONTENT_DOCUMENT_TYPES,
    "financial_statement",
)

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
    """Compile a case-insensitive regex matching a phrase on non-alphanumeric boundaries."""
    # A plain \b is unreliable for phrases that end in punctuation (for
    # example "dr."), so use explicit non-alphanumeric boundaries instead.
    return re.compile(
        r"(?<![a-z0-9])" + re.escape(phrase) + r"(?![a-z0-9])",
        re.IGNORECASE,
    )


def _signals(*items: tuple[str, float]) -> tuple[_Signal, ...]:
    """Build weighted compiled signal tuples from phrase and weight pairs."""
    return tuple(_Signal(phrase, weight, _phrase_pattern(phrase)) for phrase, weight in items)


_KEYWORD_SIGNALS: dict[str, tuple[_Signal, ...]] = {
    "invoice": _signals(
        ("tax invoice", 3.0),
        ("business invoice", 3.0),
        ("sales invoice", 3.0),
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
        ("fee receipt", 3.4),
        ("fees receipt", 3.4),
        ("tuition fee", 2.0),
        ("tuition fees", 2.0),
        ("received with thanks", 2.0),
        ("payment details", 1.2),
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
        ("grade card", 3.6),
        ("marks statement", 3.2),
        ("marks obtained", 2.6),
        ("max marks", 2.4),
        ("maximum marks", 2.4),
        ("subject code", 2.0),
        ("sgpa", 2.2),
        ("cgpa", 2.2),
        ("credit points", 1.8),
        ("credits", 1.0),
        ("marks", 1.2),
        ("maks", 1.2),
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
    "financial_statement": _signals(
        ("financial statement", 3.6),
        ("bank statement", 3.6),
        ("account statement", 3.2),
        ("balance sheet", 3.2),
        ("income statement", 3.2),
        ("profit and loss", 3.2),
        ("cash flow", 2.6),
        ("accounts receivable", 2.4),
        ("aging report", 2.8),
        ("statement date", 2.0),
        ("opening balance", 2.2),
        ("closing balance", 2.2),
        ("amount paid", 1.8),
        ("amt paid", 1.8),
        ("balance due", 1.8),
        ("aging", 1.2),
        ("collections", 1.2),
        ("payer type", 1.2),
        ("charges", 0.7),
        ("financial", 1.0),
        ("statement", 0.5),
    ),
    "data_table": _signals(
        ("spreadsheet", 2.4),
        ("data table", 2.2),
        ("worksheet", 1.8),
        ("salesperson", 0.9),
        ("order date", 0.8),
        ("order amount", 0.8),
        ("order id", 0.7),
        ("units", 0.4),
        ("country", 0.3),
    ),
}


def _normalise_text(text: str) -> str:
    """Collapse whitespace in text into single spaces."""
    return " ".join((text or "").split())


def _top_line(text: str) -> str:
    """Return the first non-empty normalised line of text."""
    for line in (text or "").splitlines():
        cleaned = _normalise_text(line)
        if cleaned:
            return cleaned
    return ""


def _header_text(headers: Iterable[str]) -> str:
    """Join table headers into a single lowercased, whitespace-normalised string."""
    return _normalise_text(" ".join(headers)).casefold()


def score_document(text: str, headers: Iterable[str] = ()) -> dict[str, float]:
    """Return raw evidence per type. Exposed for tests and diagnostics."""
    haystack = _normalise_text(text)
    header_text = _header_text(headers)
    top_prefix = _top_line(text)[:48].casefold()
    scores = {label: 0.0 for label in SCORED_DOCUMENT_TYPES}

    for label, signals in _KEYWORD_SIGNALS.items():
        for signal in signals:
            occurrences = min(len(signal.pattern.findall(haystack)), 2)
            scores[label] += signal.weight * occurrences
        for signal in signals:
            if signal.phrase in header_text:
                scores[label] += signal.weight * 0.5

    # A clear title at the top of the page is strong evidence even when OCR
    # garbles the rest of a small or stylised image.
    if "invoice" in top_prefix:
        scores["invoice"] += 2.0

    # Table-shape signals complement the words that appear inside headers.
    invoice_headers = {"item", "description", "particular", "product"}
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

    # Marks tables often label columns simply as "Student / Marks / Fees" or
    # "Student / Marks / Grade" rather than using a "Subject Code" header.
    if ("marks" in header_text or "maks" in header_text) and any(
        token in header_text
        for token in (
            "student",
            "subject",
            "grade",
            "semester",
            "exam",
            "examination",
            "score",
        )
    ):
        scores["evaluation_sheet"] += 3.0

    # Accounting/financial reports often lose their headings in OCR but keep
    # dense currency and percentage columns. Do not apply this to strong
    # invoice/receipt headings, which can also contain currency values.
    currency_tokens = len(re.findall(r"[$€£]\s*\d", text or ""))
    percent_tokens = len(re.findall(r"\d[\d.,]*\s*%", text or ""))
    strong_title = any(
        marker in top_prefix
        for marker in (
            "invoice",
            "receipt",
            "prescription",
            "marksheet",
            "mark sheet",
            "grade card",
            "application form",
        )
    )
    if not strong_title and currency_tokens >= 8 and percent_tokens >= 5:
        scores["financial_statement"] += (
            2.4
            + min(currency_tokens, 20) * 0.05
            + min(percent_tokens, 15) * 0.06
        )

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
        label: scores[label] for label in PRIMARY_DOCUMENT_TYPES
    }
    best_label, best_score = max(
        content_scores.items(),
        key=lambda item: (item[1], -PRIMARY_DOCUMENT_TYPES.index(item[0])),
    )
    ordered = sorted(content_scores.values(), reverse=True)
    second_score = ordered[1] if len(ordered) > 1 else 0.0
    unknown_score = scores["unknown"]

    if (
        best_score >= MIN_EVIDENCE
        and unknown_score < max(MIN_EVIDENCE, best_score * CONFLICT_RATIO)
        and not (
            second_score >= CONFLICT_MIN_SECOND
            and second_score + 1e-9 >= best_score * CONFLICT_RATIO
        )
    ):
        confidence = best_score / (best_score + max(second_score, 0.0) + 1.0)
        if confidence >= confidence_threshold:
            return DocumentType(
                label=best_label,
                confidence=round(min(0.99, max(0.0, confidence)), 4),
            )

    # Generic data tables are only reported when no specific type won, so
    # order/quantity columns on an invoice do not trigger a conflict.
    data_score = scores["data_table"]
    if (
        data_score >= MIN_EVIDENCE
        and data_score >= best_score
        and data_score >= unknown_score
    ):
        confidence = data_score / (data_score + max(best_score, 0.0) + 1.0)
        if confidence >= confidence_threshold:
            return DocumentType(
                label="data_table",
                confidence=round(min(0.99, max(0.0, confidence)), 4),
            )

    return DocumentType()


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
