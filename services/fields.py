from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Sequence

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
    r"\b(?:INVOICE|INV|BILL|RECEIPT)(?![A-Za-z0-9])[\s#.:-]*([A-Z0-9][A-Z0-9/_-]{1,})\b",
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
    return re.sub(r"^[^a-z0-9]+|[^a-z0-9]+$", "", value.lower())


def _alias_tokens(alias: str) -> tuple[str, ...]:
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
    return [_normalise_token(word.text) for word in line.words]


_HEADER_WORDS = {
    "amount",
    "balance",
    "bill",
    "category",
    "code",
    "date",
    "dated",
    "description",
    "discount",
    "item",
    "items",
    "marks",
    "max",
    "medium",
    "name",
    "no",
    "number",
    "obtained",
    "paid",
    "particular",
    "particulars",
    "price",
    "qty",
    "quantity",
    "rate",
    "receipt",
    "sno",
    "sr",
    "subject",
    "subtotal",
    "tax",
    "total",
    "unit",
    "units",
    "vendor",
}
_HEADER_STEMS = (
    "description",
    "category",
    "quantity",
    "subtotal",
    "vendor",
    "invoice",
)


def _is_header_token(token: str) -> bool:
    if not token:
        return False
    if token in _HEADER_WORDS:
        return True
    return len(token) >= 4 and any(stem.startswith(token) for stem in _HEADER_STEMS)


def _looks_like_header_line(line: TextLine) -> bool:
    """Reject table header rows so their labels are not read as field values."""
    tokens = [token for token in _line_tokens(line) if token]
    if not tokens:
        return False
    keyword_tokens = sum(1 for token in tokens if _is_header_token(token))
    if line.text.count("|") >= 2 and keyword_tokens >= 2:
        return True
    return keyword_tokens >= 4 and keyword_tokens >= 0.6 * len(tokens)


def _match_label(line: TextLine) -> tuple[FieldRule, int, int] | None:
    tokens = _line_tokens(line)
    best: tuple[int, int, FieldRule, int, int] | None = None
    for rule, alias in _ALIAS_MATCHERS:
        length = len(alias)
        if length == 0 or length > len(tokens):
            continue
        # A field label must start the line. Aliases appearing in the middle
        # are usually column headings or ordinary prose.
        if tuple(tokens[:length]) != alias:
            continue
        candidate = (length, -FIELD_RULES.index(rule), rule, 0, length)
        if best is None or candidate[:2] > best[:2]:
            best = candidate
    if best is None:
        return None
    return best[2], best[3], best[4]


def _starts_with_label(line: TextLine) -> bool:
    return _match_label(line) is not None


def _clean_value(text: str) -> str:
    cleaned = " ".join(text.split()).strip()
    return cleaned.strip(":;-–—|")


def _words_bbox_text(words: Sequence[Word]) -> str:
    return _clean_value(" ".join(word.text for word in words))


def _confidence(words: Sequence[Word]) -> float:
    if not words:
        return 0.0
    return min(word.confidence for word in words)


def _value_below(line_index: int, lines: Sequence[TextLine]) -> TextLine | None:
    line = lines[line_index]
    if line_index + 1 >= len(lines):
        return None
    label_box = line.bbox
    label_height = max(1.0, label_box[3] - label_box[1])
    for candidate in lines[line_index + 1 : line_index + 4]:
        gap = candidate.bbox[1] - label_box[3]
        if gap > max(label_height * 2.4, 90):
            break
        if _starts_with_label(candidate) or _looks_like_header_line(candidate):
            continue
        horizontal_overlap = min(label_box[2], candidate.bbox[2]) - max(
            label_box[0], candidate.bbox[0]
        )
        if horizontal_overlap > 0:
            return candidate
    return None


def _make_field(
    rule: FieldRule,
    label_words: Sequence[Word],
    value_words: Sequence[Word],
    page_number: int,
    threshold: float,
    below_label: bool,
) -> FieldValue | None:
    if not value_words:
        return None
    raw_value = _words_bbox_text(value_words)
    if not raw_value or "|" in raw_value:
        return None
    value_tokens = [
        token
        for token in (_normalise_token(part) for part in raw_value.split())
        if token
    ]
    if value_tokens and all(_is_header_token(token) for token in value_tokens):
        return None

    flags: list[str] = []
    try:
        value = normalise_field_value(raw_value, rule.data_type)
    except CoercionError:
        # Typed fields (dates, numbers) must parse. Keeping the raw text would
        # export table headings or stray words as if they were real values.
        if rule.data_type in {"date", "decimal", "integer", "boolean"}:
            return None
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


def _pattern_fields(
    lines: Sequence[TextLine],
    existing: dict[str, FieldValue],
    page_number: int,
    threshold: float,
) -> None:
    for line in lines:
        if _looks_like_header_line(line):
            continue
        text = line.text

        if "invoice_no" not in existing:
            for match in INVOICE_PATTERN.finditer(text):
                captured = match.group(1).strip(" .,:;-")
                if not captured or captured.upper() in {"NO", "NUMBER", "DATE", "TOTAL"}:
                    continue
                words = line.words
                value_word = next(
                    (word for word in words if captured and captured in word.text),
                    words[-1] if words else None,
                )
                if value_word is None:
                    continue
                field = _make_field(
                    next(rule for rule in FIELD_RULES if rule.key == "invoice_no"),
                    words,
                    [value_word],
                    page_number,
                    threshold,
                    False,
                )
                if field is not None:
                    existing[field.key] = field
                    break

        if "total" not in existing:
            match = TOTAL_PATTERN.search(text)
            if match is not None:
                words = line.words
                value_word = next(
                    (
                        word
                        for word in words
                        if re.search(r"\d", word.text)
                    ),
                    words[-1] if words else None,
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
                    )
                    if field is not None:
                        existing[field.key] = field

        if "roll_no" not in existing:
            match = ROLL_PATTERN.search(text)
            if match is not None:
                captured = match.group(1).strip(" .,:;-")
                if captured and captured.upper() not in {"NO", "NUMBER"}:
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

    fields: dict[str, FieldValue] = {}
    for index, line in enumerate(lines):
        if _looks_like_header_line(line):
            continue
        match = _match_label(line)
        if match is None:
            continue
        rule, start, end = match
        label_words = line.words[start:end]
        value_words = line.words[end:]
        below = False
        if not value_words:
            below_line = _value_below(index, lines)
            if below_line is not None:
                value_words = list(below_line.words)
                below = True
        field = _make_field(
            rule,
            label_words,
            value_words,
            page_number,
            low_confidence_threshold,
            below,
        )
        if field is None:
            continue
        current = fields.get(field.key)
        if current is None or field.confidence > current.confidence:
            fields[field.key] = field

    _pattern_fields(lines, fields, page_number, low_confidence_threshold)

    order = {rule.key: index for index, rule in enumerate(FIELD_RULES)}
    return sorted(fields.values(), key=lambda field: order.get(field.key, 999))
