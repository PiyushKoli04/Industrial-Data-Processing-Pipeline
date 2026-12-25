from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Sequence

from schemas import FieldValue, SourceRef, Word
from services.layout import TextLine, group_lines, union_bbox, words_outside_regions
from services.validation import CoercionError, normalise_field_value


@dataclass(frozen=True)
class FieldRule:
    key: str
    label: str
    data_type: str
    aliases: tuple[str, ...]


FIELD_RULES: tuple[FieldRule, ...] = (
    FieldRule(
        "invoice_date",
        "Invoice Date",
        "date",
        ("invoice date", "bill date", "issue date", "date", "dated"),
    ),
    FieldRule(
        "due_date",
        "Due Date",
        "date",
        ("payment due", "due date", "due on"),
    ),
    FieldRule(
        "invoice_no",
        "Invoice No",
        "text",
        (
            "invoice no",
            "invoice number",
            "invoice #",
            "inv no",
            "inv number",
            "bill no",
            "bill number",
            "receipt no",
            "receipt number",
            "invoice",
        ),
    ),
    FieldRule(
        "purchase_order",
        "Purchase Order",
        "text",
        ("purchase order", "po number", "po no", "p.o. no"),
    ),
    FieldRule(
        "total",
        "Total",
        "decimal",
        ("grand total", "total amount", "invoice total", "amount due", "balance due", "total"),
    ),
    FieldRule(
        "subtotal",
        "Subtotal",
        "decimal",
        ("sub total", "subtotal", "net amount"),
    ),
    FieldRule(
        "tax",
        "Tax",
        "decimal",
        ("tax amount", "tax", "vat", "gst"),
    ),
    FieldRule(
        "customer_name",
        "Customer",
        "text",
        (
            "customer name",
            "customer",
            "bill to",
            "billed to",
            "sold to",
            "buyer",
            "client",
        ),
    ),
    FieldRule(
        "vendor_name",
        "Vendor",
        "text",
        ("vendor name", "vendor", "seller", "supplier", "company", "from"),
    ),
    FieldRule(
        "roll_no",
        "Roll No",
        "text",
        (
            "roll number",
            "enrollment no",
            "enrolment no",
            "registration no",
            "student id",
            "reg no",
            "roll no",
            "roll",
        ),
    ),
    FieldRule(
        "student_name",
        "Student Name",
        "text",
        ("student name", "candidate name", "student", "candidate"),
    ),
    FieldRule(
        "phone",
        "Phone",
        "text",
        ("phone no", "mobile no", "contact no", "phone", "mobile", "contact"),
    ),
    FieldRule(
        "email",
        "Email",
        "text",
        ("email id", "e-mail", "email"),
    ),
    FieldRule(
        "address",
        "Address",
        "text",
        ("billing address", "shipping address", "address"),
    ),
    FieldRule(
        "payment_method",
        "Payment Method",
        "text",
        ("payment method", "payment mode", "paid by", "tendered", "tender", "cash", "card"),
    ),
    FieldRule(
        "cashier",
        "Cashier",
        "text",
        ("cashier", "served by", "operator"),
    ),
    FieldRule(
        "subject",
        "Subject",
        "text",
        ("subject name", "subject code", "subject", "paper"),
    ),
    FieldRule(
        "marks_obtained",
        "Marks Obtained",
        "decimal",
        ("marks obtained", "obtained marks", "marks scored", "score", "marks"),
    ),
    FieldRule(
        "max_marks",
        "Max Marks",
        "decimal",
        ("maximum marks", "max marks", "full marks", "out of"),
    ),
    FieldRule(
        "grade",
        "Grade",
        "text",
        ("grade", "division", "result"),
    ),
    FieldRule(
        "semester",
        "Semester",
        "text",
        ("semester", "term"),
    ),
    FieldRule(
        "patient_name",
        "Patient",
        "text",
        ("patient name", "name of patient", "patient"),
    ),
    FieldRule(
        "prescription_date",
        "Prescription Date",
        "date",
        ("prescription date", "date of prescription", "rx date"),
    ),
    FieldRule(
        "diagnosis",
        "Diagnosis",
        "text",
        ("diagnosis", "condition", "dx"),
    ),
    FieldRule(
        "medicine",
        "Medicine",
        "text",
        ("medicine", "medication", "drug", "tablet", "capsule", "syrup"),
    ),
    FieldRule(
        "dosage",
        "Dosage",
        "text",
        ("dosage", "dose", "directions", "frequency", "sig"),
    ),
    FieldRule(
        "doctor_name",
        "Doctor",
        "text",
        ("doctor name", "doctor", "prescriber", "physician", "dr"),
    ),
    FieldRule(
        "clinic_name",
        "Clinic",
        "text",
        ("clinic name", "clinic", "hospital", "medical center"),
    ),
    FieldRule(
        "date_of_birth",
        "Date of Birth",
        "date",
        ("date of birth", "birth date", "dob"),
    ),
    FieldRule(
        "course",
        "Course",
        "text",
        ("course name", "course", "program"),
    ),
)

INVOICE_PATTERN = re.compile(
    r"\b(?:INVOICE|INV|BILL|RECEIPT)\b[\s#.:-]*([A-Z0-9][A-Z0-9/_-]{1,})\b",
    re.IGNORECASE,
)
TOTAL_PATTERN = re.compile(
    r"\b(?:grand\s+)?total\b[^\d]{0,12}([₹$€£]?\s?\d[\d,]*(?:[.,]\d{2})?)",
    re.IGNORECASE,
)
EMAIL_PATTERN = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)
ROLL_PATTERN = re.compile(
    r"\b(?:roll|enrollment|enrolment|registration)\s*(?:no|number)?[\s.:#-]*([A-Z0-9][A-Z0-9/_-]{1,})\b",
    re.IGNORECASE,
)


def _normalise_token(value: str) -> str:
    """Lowercase a token and strip leading and trailing punctuation."""
    return re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", value.lower())


def _alias_tokens(alias: str) -> tuple[str, ...]:
    """Split a field alias into normalised non-empty word tokens."""
    return tuple(
        token
        for token in (_normalise_token(part) for part in alias.split())
        if token
    )


_ALIAS_MATCHERS: list[tuple[FieldRule, tuple[str, ...]]] = [
    (rule, _alias_tokens(alias))
    for rule in FIELD_RULES
    for alias in rule.aliases
]


def _line_tokens(line: TextLine) -> list[str]:
    """Return the normalised text token for each word in a line."""
    return [_normalise_token(word.text) for word in line.words]


def _match_label(line: TextLine) -> tuple[FieldRule, int, int] | None:
    """Match the longest field label at the start of a line segment."""
    tokens = _line_tokens(line)
    best: tuple[int, int, FieldRule, int, int] | None = None
    for rule, alias in _ALIAS_MATCHERS:
        length = len(alias)
        if length == 0 or length > len(tokens):
            continue
        if tuple(tokens[:length]) != alias:
            continue
        candidate = (length, -FIELD_RULES.index(rule), rule, 0, length)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    if best is None:
        return None
    return best[2], best[3], best[4]


def _starts_with_label(line: TextLine) -> bool:
    """Return True if a line segment starts with a recognised field label."""
    return _match_label(line) is not None


def _split_visual_line(line: TextLine) -> list[TextLine]:
    """Split one ragged OCR line at wide horizontal column gaps."""
    words = sorted(line.words, key=lambda word: (word.bbox[0], word.bbox[1]))
    if not words:
        return []
    gap_limit = max(24.0, line.height * 1.5)
    groups: list[list[Word]] = [[words[0]]]
    right_edge = words[0].bbox[2]
    for word in words[1:]:
        if word.bbox[0] - right_edge > gap_limit:
            groups.append([word])
        else:
            groups[-1].append(word)
        right_edge = max(right_edge, word.bbox[2])
    return [TextLine(tuple(group)) for group in groups]


def _clean_value(text: str) -> str:
    """Normalise whitespace and strip surrounding delimiter punctuation from a field value."""
    cleaned = " ".join(text.split()).strip()
    return cleaned.strip(":;-–—|")


def _clean_pattern_text(text: str) -> str:
    """Normalise whitespace and strip surrounding punctuation from regex-matched text."""
    return " ".join(text.split()).strip(" .,:;-–—|")


def _words_bbox_text(words: Sequence[Word]) -> str:
    """Join words with spaces and clean surrounding value delimiters."""
    return _clean_value(" ".join(word.text for word in words))


def _confidence(words: Sequence[Word]) -> float:
    """Return the minimum OCR confidence across a sequence of words."""
    if not words:
        return 0.0
    return min(word.confidence for word in words)


def _is_connector_word(text: str) -> bool:
    """Return True if text consists only of non-alphanumeric separator characters."""
    stripped = text.strip()
    return bool(stripped) and not any(
        character.isalnum() or character in "₹$€£¥" for character in stripped
    )


def _trim_connector_words(words: Sequence[Word]) -> list[Word]:
    """Strip leading and trailing punctuation-only words from a word sequence."""
    start = 0
    while start < len(words) and _is_connector_word(words[start].text):
        start += 1
    end = len(words)
    while end > start and _is_connector_word(words[end - 1].text):
        end -= 1
    return list(words[start:end])


def _parsed_span(
    words: Sequence[Word], data_type: str
) -> tuple[list[Word], Any] | None:
    """Find a parseable trailing span, ignoring label-side qualifiers."""
    if data_type == "text":
        raw = _words_bbox_text(words)
        if not raw:
            return None
        return list(words), raw
    for start in range(len(words)):
        subset = list(words[start:])
        raw = _words_bbox_text(subset)
        if not raw:
            continue
        try:
            value = normalise_field_value(raw, data_type)
        except CoercionError:
            continue
        return subset, value
    return None


def _value_below_segment(
    row_index: int,
    label_segment: TextLine,
    rows: Sequence[TextLine],
    segments_by_row: Sequence[Sequence[TextLine]],
) -> TextLine | None:
    """Find the nearest non-label segment horizontally overlapping directly below a label."""
    if row_index >= len(rows):
        return None
    label_row = rows[row_index]
    label_box = label_segment.bbox
    label_height = max(1.0, label_row.height)
    for candidate_index in range(row_index + 1, min(len(rows), row_index + 4)):
        candidate_row = rows[candidate_index]
        gap = candidate_row.bbox[1] - label_row.bbox[3]
        if gap > max(label_height * 2.4, 90):
            break
        for candidate in segments_by_row[candidate_index]:
            if _starts_with_label(candidate):
                continue
            overlap = min(label_box[2], candidate.bbox[2]) - max(
                label_box[0], candidate.bbox[0]
            )
            if overlap > 0:
                return candidate
    return None


def _make_field(
    rule: FieldRule,
    label_words: Sequence[Word],
    value_words: Sequence[Word],
    page_number: int,
    threshold: float,
    below_label: bool,
    raw_value: str | None = None,
) -> FieldValue | None:
    """Build a normalised FieldValue with confidence and quality flags from matched words."""
    if not value_words:
        return None
    if raw_value is None:
        raw_value = _words_bbox_text(value_words)
    if not raw_value:
        return None

    flags: list[str] = []
    try:
        value = normalise_field_value(raw_value, rule.data_type)
    except CoercionError:
        value = raw_value
        flags.append("unparsed")

    confidence = min(_confidence(label_words), _confidence(value_words))
    if confidence < threshold:
        flags.append("low_confidence")
    if below_label:
        flags.append("below_label")

    return FieldValue(
        key=rule.key,
        label=rule.label,
        raw_value=raw_value,
        value=value,
        data_type=rule.data_type,
        confidence=max(0.0, min(1.0, confidence)),
        source=SourceRef(page=page_number, bbox=union_bbox(word.bbox for word in value_words)),
        flags=flags,
    )


def _field_quality(field: FieldValue) -> tuple[float, int, int]:
    """Return a sort key ranking a field candidate by confidence, placement, and parse status."""
    return (
        field.confidence,
        0 if "below_label" in field.flags else 1,
        0 if "unparsed" in field.flags else 1,
    )


def _has_word_colon(text: str) -> bool:
    """True for labels/prose like ``Exam:`` or ``Average: Add ...``.

    Colons inside times such as ``10:30`` are not label markers.
    """
    return re.search(r"[A-Za-z]:|:[A-Za-z]", text) is not None


def _trailing_value_allowed(
    rule: FieldRule, label_words: Sequence[Word], trailing: Sequence[Word]
) -> bool:
    """Return False when trailing words look like a heading, prose, or compound label."""
    if not trailing:
        return False
    if any(_has_word_colon(word.text) for word in trailing):
        return False
    if (
        rule.key == "grade"
        and len(label_words) == 1
        and not label_words[0].text.rstrip().endswith((":", "#"))
        and _normalise_token(trailing[0].text) in {"card", "sheet", "report", "point", "points"}
    ):
        return False
    return not (
        rule.key == "student_name"
        and len(label_words) == 1
        and not label_words[0].text.rstrip().endswith((":", "#"))
    )


def _pattern_fields(
    lines: Sequence[TextLine],
    existing: dict[str, FieldValue],
    page_number: int,
    threshold: float,
) -> None:
    """Fill missing invoice_no, total, email, and roll_no fields using regex patterns."""
    for line in lines:
        text = line.text

        if "invoice_no" not in existing:
            match = None
            fallback_match = None
            for candidate_match in INVOICE_PATTERN.finditer(text):
                captured = candidate_match.group(1).strip(" .,:;-")
                if not captured or captured.upper() in {
                    "NO",
                    "NUMBER",
                    "DATE",
                    "TOTAL",
                }:
                    continue
                if fallback_match is None:
                    fallback_match = candidate_match
                if re.search(r"\d", captured):
                    match = candidate_match
                    break
            if match is None:
                match = fallback_match
            if match is not None:
                captured = match.group(1).strip(" .,:;-")
                words = line.words
                value_word = next(
                    (word for word in words if captured and captured in word.text),
                    words[-1] if words else None,
                )
                if value_word is not None:
                    field = _make_field(
                        next(rule for rule in FIELD_RULES if rule.key == "invoice_no"),
                        words,
                        [value_word],
                        page_number,
                        threshold,
                        False,
                        raw_value=_clean_pattern_text(value_word.text),
                    )
                    if field is not None:
                        existing[field.key] = field

        if "total" not in existing:
            match = TOTAL_PATTERN.search(text)
            if match is not None:
                captured = match.group(1).strip()
                words = line.words
                value_word = next(
                    (
                        word
                        for word in words
                        if captured and captured in word.text
                    ),
                    next(
                        (
                            word
                            for word in words
                            if re.search(r"\d", word.text)
                        ),
                        words[-1] if words else None,
                    ),
                )
                if value_word is not None:
                    field = _make_field(
                        next(rule for rule in FIELD_RULES if rule.key == "total"),
                        words,
                        [value_word],
                        page_number,
                        threshold,
                        False,
                    )
                    if field is not None:
                        existing[field.key] = field

        if "email" not in existing:
            match = EMAIL_PATTERN.search(text)
            if match is not None:
                value_word = next(
                    (word for word in line.words if "@" in word.text),
                    line.words[-1] if line.words else None,
                )
                if value_word is not None:
                    field = _make_field(
                        next(rule for rule in FIELD_RULES if rule.key == "email"),
                        line.words,
                        [value_word],
                        page_number,
                        threshold,
                        False,
                        raw_value=_clean_pattern_text(value_word.text),
                    )
                    if field is not None:
                        existing[field.key] = field

        if "roll_no" not in existing:
            match = None
            fallback_match = None
            for candidate_match in ROLL_PATTERN.finditer(text):
                captured = candidate_match.group(1).strip(" .,:;-")
                if not captured or captured.upper() in {"NO", "NUMBER"}:
                    continue
                if fallback_match is None:
                    fallback_match = candidate_match
                if re.search(r"\d", captured):
                    match = candidate_match
                    break
            if match is None:
                match = fallback_match
            if match is not None:
                captured = match.group(1).strip(" .,:;-")
                value_word = next(
                    (word for word in line.words if captured in word.text),
                    line.words[-1] if line.words else None,
                )
                if value_word is not None:
                    field = _make_field(
                        next(rule for rule in FIELD_RULES if rule.key == "roll_no"),
                        line.words,
                        [value_word],
                        page_number,
                        threshold,
                        False,
                        raw_value=_clean_pattern_text(value_word.text),
                    )
                    if field is not None:
                        existing[field.key] = field


def extract_fields(
    words: Sequence[Word],
    page_number: int,
    low_confidence_threshold: float = 0.75,
    exclude_bboxes: Sequence[Sequence[float]] | None = None,
) -> list[FieldValue]:
    """Extract a small, deterministic set of labelled values from OCR words."""
    filtered = words_outside_regions(words, exclude_bboxes or [])
    lines = group_lines(filtered)
    if not lines:
        return []

    segments_by_row = [_split_visual_line(line) for line in lines]
    fields: dict[str, FieldValue] = {}
    for row_index, segments in enumerate(segments_by_row):
        for segment_index, segment in enumerate(segments):
            match = _match_label(segment)
            if match is None:
                continue
            rule, start, end = match
            label_words = segment.words[start:end]
            trailing = _trim_connector_words(segment.words[end:])

            field: FieldValue | None = None
            if trailing:
                if not _trailing_value_allowed(rule, label_words, trailing):
                    # The line is a heading, compound label or prose sentence,
                    # not a field followed by a value. Do not steal a value
                    # from a lower line either.
                    continue
                parsed = _parsed_span(trailing, rule.data_type)
                if parsed is not None:
                    subset, _ = parsed
                    field = _make_field(
                        rule,
                        label_words,
                        subset,
                        page_number,
                        low_confidence_threshold,
                        False,
                    )

            # A label and its value are often separate visual columns on the
            # same row (e.g. "Subtotal    $2,400.00", "Tax (10%)    $240.00").
            if field is None:
                for other in segments[segment_index + 1 :]:
                    if _starts_with_label(other):
                        continue
                    other_words = _trim_connector_words(other.words)
                    parsed = _parsed_span(other_words, rule.data_type)
                    if parsed is None:
                        continue
                    subset, _ = parsed
                    field = _make_field(
                        rule,
                        label_words,
                        subset,
                        page_number,
                        low_confidence_threshold,
                        False,
                    )
                    if field is not None:
                        break

            if field is None and trailing:
                field = _make_field(
                    rule,
                    label_words,
                    trailing,
                    page_number,
                    low_confidence_threshold,
                    False,
                )

            if field is None and not trailing:
                below = _value_below_segment(
                    row_index, segment, lines, segments_by_row
                )
                if below is not None:
                    below_words = _trim_connector_words(below.words)
                    if below_words:
                        parsed = _parsed_span(below_words, rule.data_type)
                        if parsed is not None:
                            below_words, _ = parsed
                        if below_words:
                            field = _make_field(
                                rule,
                                label_words,
                                below_words,
                                page_number,
                                low_confidence_threshold,
                                True,
                            )

            if field is None:
                continue
            current = fields.get(field.key)
            if current is None or _field_quality(field) > _field_quality(current):
                fields[field.key] = field

    _pattern_fields(lines, fields, page_number, low_confidence_threshold)

    order = {rule.key: index for index, rule in enumerate(FIELD_RULES)}
    return sorted(fields.values(), key=lambda field: order.get(field.key, 999))
