from __future__ import annotations

import json
import math
import re
from collections import Counter
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from statistics import median
from typing import Any

from schemas import DocumentResult, FieldValue
from services.storage import UnsafePathError, safe_join

NUMERIC_TYPES = {"integer", "decimal"}

MISSING_TOKENS = {
    "",
    "-",
    "--",
    "---",
    "—",
    "–",
    "?",
    "??",
    "n/a",
    "na",
    "n.a.",
    "nil",
    "null",
    "none",
    "nan",
    "not available",
}

ID_TOKENS = {
    "id",
    "phone",
    "mobile",
    "zip",
    "zipcode",
    "postal",
    "postalcode",
    "pincode",
    "roll",
    "rollno",
}

ID_HEADER_VALUES = ID_TOKENS | {
    "no",
    "number",
    "code",
    "ref",
    "reference",
    "invoice",
    "invoiceno",
    "invoicenumber",
    "orderno",
    "orderid",
    "receiptno",
}

ID_HEADER_SUFFIXES = (
    "_id",
    "_no",
    "_num",
    "_number",
    "_code",
    "_ref",
    "_reference",
)

DATE_TOKENS = {
    "date",
    "time",
    "day",
    "month",
    "year",
    "dob",
    "birthday",
    "timestamp",
    "created",
    "updated",
}

NUMERIC_HEADER_HINTS = {
    "amount",
    "amt",
    "total",
    "subtotal",
    "price",
    "cost",
    "qty",
    "quantity",
    "units",
    "unit",
    "count",
    "marks",
    "mark",
    "maks",
    "score",
    "scores",
    "fees",
    "fee",
    "tax",
    "vat",
    "gst",
    "discount",
    "balance",
    "rate",
    "percent",
    "percentage",
    "pct",
    "salary",
    "wage",
    "revenue",
    "sales",
    "profit",
    "loss",
    "value",
    "weight",
    "height",
    "age",
    "duration",
    "hours",
    "loans",
    "collections",
    "charges",
    "paid",
    "due",
    "avg",
    "average",
}

METHOD_LABELS = {
    "recommended": "AI recommended",
    "mean": "Mean",
    "median": "Median",
    "mode": "Mode",
    "linear_interpolation": "Linear interpolation",
    "forward_fill": "Previous value",
    "backward_fill": "Next value",
    "manual": "Manual entry",
}

AI_METHODS = (
    "recommended",
    "mean",
    "median",
    "mode",
    "linear_interpolation",
    "forward_fill",
    "backward_fill",
)

METHOD_ALIASES = {
    "ai": "recommended",
    "ai_recommended": "recommended",
    "interpolate": "linear_interpolation",
    "interpolation": "linear_interpolation",
    "linear": "linear_interpolation",
    "ffill": "forward_fill",
    "forward": "forward_fill",
    "bfill": "backward_fill",
    "backward": "backward_fill",
}


class ImputationError(ValueError):
    """A requested missing-value fill cannot be applied."""


def is_missing_text(value: Any) -> bool:
    """Return True if a value is None or matches a known missing-value placeholder."""
    if value is None:
        return True
    text = str(value).strip()
    return text.casefold() in MISSING_TOKENS


def _numeric_text(text: Any) -> str | None:
    """Strip currency, percent, and grouping symbols to isolate a numeric string."""
    raw = str(text or "").strip()
    if not raw or is_missing_text(raw):
        return None
    negative = raw.startswith("(") and raw.endswith(")")
    if negative:
        raw = raw[1:-1].strip()
    raw = re.sub(r"%\s*$", "", raw).strip()
    raw = re.sub(
        r"^(?:rs\.?|inr|usd|eur|gbp|aud|cad|aed)\s*",
        "",
        raw,
        flags=re.IGNORECASE,
    )
    raw = re.sub(r"^[\$€£¥₹]\s*", "", raw)
    raw = re.sub(
        r"\s*(?:rs\.?|inr|usd|eur|gbp|aud|cad|aed)$",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    if re.fullmatch(r"[-+]?\d{1,3}(?: \d{3})+(?:\.\d+)?", raw):
        raw = raw.replace(" ", "")
    raw = raw.replace(",", "").strip()
    if negative and not raw.startswith(("+", "-")):
        raw = f"-{raw}"
    if not re.fullmatch(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)", raw):
        return None
    return raw


def parse_numeric(value: Any) -> float | None:
    """Parse a finite float from a number or formatted numeric string, or return None."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        number = float(value)
        return number if math.isfinite(number) else None
    core = _numeric_text(value)
    if core is None:
        return None
    try:
        number = float(core)
    except ValueError:
        return None
    if not math.isfinite(number):
        return None
    return number


def _decimal_places(text: str) -> int:
    """Count the number of digits after the decimal point in a numeric string."""
    core = _numeric_text(text)
    if core is None or "." not in core:
        return 0
    return len(core.split(".", 1)[1])


def _detect_data_type(raw_values: list[str], numbers: list[float]) -> str:
    """Infer whether a numeric series is 'integer' or 'decimal' from its values and text."""
    has_decimal_point = any(_decimal_places(value) > 0 for value in raw_values)
    if numbers and all(float(number).is_integer() for number in numbers) and not has_decimal_point:
        return "integer"
    return "decimal"


def _detect_format(raw_values: list[str], data_type: str) -> dict[str, Any]:
    """Detect majority percent, currency, thousands-separator, and decimal-place formatting."""
    total = max(1, len(raw_values))
    percent_count = sum(1 for value in raw_values if "%" in value)
    percent = percent_count * 2 >= total
    thousands = sum(1 for value in raw_values if "," in value) * 2 >= total

    symbols: list[str] = []
    for value in raw_values:
        match = re.match(
            r"^\s*(rs\.?|inr|usd|eur|gbp|aud|cad|aed|[\$€£¥₹])",
            value,
            flags=re.IGNORECASE,
        )
        if match:
            symbols.append(match.group(1))
    currency = ""
    if symbols and len(symbols) * 2 >= total:
        currency = Counter(symbols).most_common(1)[0][0]

    decimals = max((_decimal_places(value) for value in raw_values), default=0)
    if data_type == "decimal" and decimals == 0:
        decimals = 2
    return {
        "percent": percent,
        "currency": currency,
        "thousands": thousands,
        "decimals": decimals,
    }


def _round_numeric(value: float, data_type: str, fmt: dict[str, Any]) -> int | float:
    """Round a numeric value half-up according to the detected data type and decimal precision."""
    try:
        decimal_value = Decimal(str(value))
    except InvalidOperation:
        decimal_value = Decimal(0)
    if data_type == "integer":
        return int(decimal_value.quantize(Decimal(1), rounding=ROUND_HALF_UP))
    decimals = int(fmt.get("decimals") or 0)
    if decimals <= 0:
        decimals = 2
    quantum = Decimal(1).scaleb(-decimals)
    rounded = decimal_value.quantize(quantum, rounding=ROUND_HALF_UP)
    return float(rounded)


def format_numeric(value: float, data_type: str, fmt: dict[str, Any]) -> str:
    """Format a numeric value with detected currency, percent, and grouping style."""
    rounded = _round_numeric(value, data_type, fmt)
    decimals = int(fmt.get("decimals") or 0)
    if data_type == "integer":
        number_text = f"{int(rounded):,}" if fmt.get("thousands") else str(int(rounded))
    else:
        if decimals <= 0:
            decimals = 2
        if fmt.get("thousands"):
            number_text = f"{float(rounded):,.{decimals}f}"
        else:
            number_text = f"{float(rounded):.{decimals}f}"
    negative = number_text.startswith("-")
    if negative:
        number_text = number_text[1:]
    prefix = str(fmt.get("currency") or "")
    suffix = "%" if fmt.get("percent") else ""
    formatted = f"{prefix}{number_text}{suffix}"
    return f"-{formatted}" if negative else formatted


def _header_tokens(header: str) -> set[str]:
    """Extract lowercase alphanumeric word tokens from a column header."""
    return set(re.findall(r"[a-z0-9]+", (header or "").lower()))


def _normalised_header(header: str) -> str:
    """Normalise a column header to lowercase snake_case."""
    return re.sub(r"[^a-z0-9]+", "_", (header or "").lower()).strip("_")


def _is_identifier_header(header: str) -> bool:
    """Return True if a header names an ID, code, phone, postal, or reference column."""
    normalised = _normalised_header(header)
    if not normalised:
        return False
    if normalised in ID_HEADER_VALUES:
        return True
    if normalised.endswith(ID_HEADER_SUFFIXES):
        return True
    tokens = _header_tokens(header)
    if tokens & {"id", "phone", "mobile", "zip", "zipcode", "postal", "pincode"}:
        return True
    if "roll" in tokens:
        return True
    return bool(tokens & {"no", "number", "code"} and not tokens & NUMERIC_HEADER_HINTS)


def _is_date_header(header: str) -> bool:
    """Return True if a header contains any date or time token."""
    return bool(_header_tokens(header) & DATE_TOKENS)


def _looks_like_identifier_values(values: list[float]) -> bool:
    """Return True if numeric values look like unique multi-digit integer identifiers."""
    if len(values) < 3:
        return False
    whole = [int(value) for value in values if float(value).is_integer()]
    if len(whole) != len(values):
        return False
    if len(set(whole)) != len(whole):
        return False
    return min(whole) >= 1000 and max(whole) <= 10**12


def _stat_number(value: float) -> int | float:
    """Round a summary statistic to 6 decimals, returning an int when whole."""
    rounded = round(float(value), 6)
    if rounded.is_integer():
        return int(rounded)
    return rounded


def _compute_statistics(values: list[float]) -> dict[str, Any]:
    """Compute count, mean, median, mode, min, and max for a list of floats."""
    if not values:
        return {
            "count": 0,
            "mean": None,
            "median": None,
            "mode": None,
            "mode_frequency": 0,
            "min": None,
            "max": None,
        }
    counts = Counter(values)
    max_frequency = max(counts.values())
    modes = sorted(value for value, count in counts.items() if count == max_frequency)
    return {
        "count": len(values),
        "mean": _stat_number(sum(values) / len(values)),
        "median": _stat_number(median(values)),
        "mode": _stat_number(modes[0]),
        "mode_frequency": max_frequency,
        "min": _stat_number(min(values)),
        "max": _stat_number(max(values)),
    }


def _suggestion(
    method: str,
    value: float,
    data_type: str,
    fmt: dict[str, Any],
    reason: str,
    *,
    label: str | None = None,
    based_on: str | None = None,
) -> dict[str, Any]:
    """Build a serialisable fill suggestion payload with formatted value and explanation."""
    rounded = _round_numeric(value, data_type, fmt)
    payload: dict[str, Any] = {
        "method": method,
        "label": label or METHOD_LABELS[method],
        "value": format_numeric(float(rounded), data_type, fmt),
        "numeric_value": rounded,
        "reason": reason,
    }
    if based_on:
        payload["based_on"] = based_on
    return payload


def _suggestions_for_position(
    position: int,
    known: list[tuple[int, float]],
    stats: dict[str, Any],
    data_type: str,
    fmt: dict[str, Any],
) -> list[dict[str, Any]]:
    """Generate ranked statistical fill suggestions for one missing position."""
    if not known:
        return []
    previous = max(((pos, value) for pos, value in known if pos < position), default=None)
    following = min(((pos, value) for pos, value in known if pos > position), default=None)

    suggestions: list[dict[str, Any]] = []

    if previous is not None and following is not None:
        prev_pos, prev_value = previous
        next_pos, next_value = following
        span = next_pos - prev_pos
        ratio = (position - prev_pos) / span if span else 0.0
        interpolated = prev_value + (next_value - prev_value) * ratio
        recommended_method = "linear_interpolation"
        recommended_value = interpolated
        recommended_reason = (
            f"Linear interpolation between {format_numeric(prev_value, data_type, fmt)} "
            f"(row {prev_pos + 1}) and {format_numeric(next_value, data_type, fmt)} "
            f"(row {next_pos + 1})."
        )
    elif previous is not None:
        prev_pos, prev_value = previous
        recommended_method = "forward_fill"
        recommended_value = prev_value
        recommended_reason = (
            f"Uses the previous known value "
            f"{format_numeric(prev_value, data_type, fmt)} (row {prev_pos + 1})."
        )
    else:
        next_pos, next_value = following  # type: ignore[misc]
        recommended_method = "backward_fill"
        recommended_value = next_value
        recommended_reason = (
            f"Uses the next known value "
            f"{format_numeric(next_value, data_type, fmt)} (row {next_pos + 1})."
        )

    suggestions.append(
        _suggestion(
            "recommended",
            recommended_value,
            data_type,
            fmt,
            f"AI recommendation: {recommended_reason}",
            label=METHOD_LABELS["recommended"],
            based_on=recommended_method,
        )
    )
    suggestions.append(
        _suggestion(
            "mean",
            float(stats["mean"]),
            data_type,
            fmt,
            f"Mean of {stats['count']} known numeric value"
            f"{'' if stats['count'] == 1 else 's'} in this column.",
        )
    )
    suggestions.append(
        _suggestion(
            "median",
            float(stats["median"]),
            data_type,
            fmt,
            f"Median of {stats['count']} known numeric value"
            f"{'' if stats['count'] == 1 else 's'}; less affected by outliers.",
        )
    )
    mode_frequency = int(stats["mode_frequency"])
    if stats["count"] == 1:
        mode_reason = "Only one known numeric value is available."
    elif mode_frequency > 1:
        mode_reason = (
            f"Most frequent value ({mode_frequency} of {stats['count']} known values)."
        )
    else:
        mode_reason = (
            f"Most frequent value; all {stats['count']} known values appear once."
        )
    suggestions.append(
        _suggestion(
            "mode",
            float(stats["mode"]),
            data_type,
            fmt,
            mode_reason,
        )
    )

    if previous is not None and following is not None:
        prev_pos, prev_value = previous
        next_pos, next_value = following
        span = next_pos - prev_pos
        ratio = (position - prev_pos) / span if span else 0.0
        interpolated = prev_value + (next_value - prev_value) * ratio
        suggestions.append(
            _suggestion(
                "linear_interpolation",
                interpolated,
                data_type,
                fmt,
                f"Linear interpolation between row {prev_pos + 1} and row {next_pos + 1}.",
            )
        )
    if previous is not None:
        prev_pos, prev_value = previous
        suggestions.append(
            _suggestion(
                "forward_fill",
                prev_value,
                data_type,
                fmt,
                f"Copies the previous known value from row {prev_pos + 1}.",
            )
        )
    if following is not None:
        next_pos, next_value = following
        suggestions.append(
            _suggestion(
                "backward_fill",
                next_value,
                data_type,
                fmt,
                f"Copies the next known value from row {next_pos + 1}.",
            )
        )
    return suggestions


def _build_group(
    *,
    kind: str,
    group_id: str,
    label: str,
    header: str,
    location: str,
    data_type: str,
    fmt: dict[str, Any],
    known: list[tuple[int, float]],
    missing_items: list[dict[str, Any]],
    base_meta: dict[str, Any],
) -> dict[str, Any]:
    """Assemble statistics and per-position suggestions for a missing-value group."""
    known = sorted(known, key=lambda item: item[0])
    values = [value for _, value in known]
    stats = _compute_statistics(values)
    if values:
        stats_display = {
            "mean": format_numeric(float(stats["mean"]), data_type, fmt),
            "median": format_numeric(float(stats["median"]), data_type, fmt),
            "mode": format_numeric(float(stats["mode"]), data_type, fmt),
            "min": format_numeric(float(stats["min"]), data_type, fmt),
            "max": format_numeric(float(stats["max"]), data_type, fmt),
        }
    else:
        stats_display = {
            "mean": None,
            "median": None,
            "mode": None,
            "min": None,
            "max": None,
        }

    missing_entries: list[dict[str, Any]] = []
    for item in missing_items:
        entry = dict(item)
        position = int(entry["position"])
        entry["suggestions"] = _suggestions_for_position(
            position, known, stats, data_type, fmt
        )
        missing_entries.append(entry)

    return {
        "id": group_id,
        "kind": kind,
        "label": label,
        "header": header,
        "location": location,
        "data_type": data_type,
        "format": fmt,
        "missing_count": len(missing_entries),
        "present_count": len(known),
        "stats": stats,
        "stats_display": stats_display,
        "missing": missing_entries,
        **base_meta,
    }


def _table_label(table_id: str) -> str:
    """Format a table identifier as a human-readable 'Table N' label."""
    digits = re.sub(r"\D", "", table_id or "")
    return f"Table {digits or table_id}"


def _detect_table_groups(page_number: int, table: Any) -> list[dict[str, Any]]:
    """Detect numeric columns in a table that contain missing values."""
    if not table.rows:
        return []
    column_count = max(
        [len(table.headers)]
        + [len(row.cells) for row in table.rows]
        + [0]
    )
    groups: list[dict[str, Any]] = []
    for column in range(column_count):
        header = (
            table.headers[column].strip()
            if column < len(table.headers) and table.headers[column]
            else ""
        )
        label = header or f"Column {column + 1}"
        raw_texts: list[str | None] = [
            row.cells[column].text if column < len(row.cells) else None
            for row in table.rows
        ]
        missing_positions = [
            index
            for index, text in enumerate(raw_texts)
            if text is not None and is_missing_text(text)
        ]
        if not missing_positions:
            continue
        present = [
            (index, text)
            for index, text in enumerate(raw_texts)
            if text is not None and not is_missing_text(text)
        ]
        if not present:
            continue
        if _is_identifier_header(header) or _is_date_header(header):
            continue

        known: list[tuple[int, float]] = []
        numeric_raw: list[str] = []
        numeric_values: list[float] = []
        for index, text in present:
            parsed = parse_numeric(text)
            if parsed is None:
                continue
            known.append((index, parsed))
            numeric_raw.append(text)
            numeric_values.append(parsed)
        if not known:
            continue

        ratio = len(known) / len(present)
        hint = bool(_header_tokens(header) & NUMERIC_HEADER_HINTS)
        if ratio < 0.5 and not (hint and ratio >= 0.3):
            continue
        if not header and _looks_like_identifier_values(numeric_values):
            continue

        data_type = _detect_data_type(numeric_raw, numeric_values)
        fmt = _detect_format(numeric_raw, data_type)
        table_label = _table_label(table.table_id)
        missing_items = []
        for index in missing_positions:
            missing_items.append(
                {
                    "kind": "table_cell",
                    "position": index,
                    "page": page_number,
                    "table_id": table.table_id,
                    "column": column,
                    "row": index,
                    "row_number": index + 1,
                    "current": raw_texts[index] or "",
                }
            )
        groups.append(
            _build_group(
                kind="table_column",
                group_id=f"table:{page_number}:{table.table_id}:{column}",
                label=label,
                header=header,
                location=(
                    f"Page {page_number} - {table_label} - {label}"
                ),
                data_type=data_type,
                fmt=fmt,
                known=known,
                missing_items=missing_items,
                base_meta={
                    "page": page_number,
                    "table_id": table.table_id,
                    "table_label": table_label,
                    "column": column,
                    "column_number": column + 1,
                },
            )
        )
    return groups


def _is_missing_field(field_value: FieldValue) -> bool:
    """Return True if a numeric field's value is empty or represents a missing token."""
    if field_value.value is None or str(field_value.value).strip() == "":
        if "manually_edited" in field_value.flags:
            return True
        return is_missing_text(field_value.raw_value)
    return False


def _detect_field_groups(result: DocumentResult) -> list[dict[str, Any]]:
    """Group missing numeric document fields across pages with their known values."""
    known_by_key: dict[str, list[tuple[int, float]]] = {}
    missing_by_key: dict[str, list[dict[str, Any]]] = {}
    meta_by_key: dict[str, dict[str, Any]] = {}

    for page in result.pages:
        for field_value in page.fields:
            if field_value.data_type not in NUMERIC_TYPES:
                continue
            key = field_value.key
            meta = meta_by_key.setdefault(
                key,
                {
                    "label": field_value.label,
                    "data_type": field_value.data_type,
                },
            )
            if field_value.data_type == "decimal":
                meta["data_type"] = "decimal"
            if _is_missing_field(field_value):
                current = (
                    ""
                    if "manually_edited" in field_value.flags
                    else (field_value.raw_value or "")
                )
                missing_by_key.setdefault(key, []).append(
                    {
                        "kind": "field",
                        "position": page.page_number,
                        "page": page.page_number,
                        "key": key,
                        "field_label": field_value.label,
                        "row": None,
                        "current": current,
                    }
                )
                continue
            raw = (
                field_value.value
                if field_value.value is not None
                else field_value.raw_value
            )
            parsed = parse_numeric(raw)
            if parsed is not None:
                known_by_key.setdefault(key, []).append(
                    (page.page_number, parsed)
                )

    groups: list[dict[str, Any]] = []
    for key, missing_items in missing_by_key.items():
        meta = meta_by_key[key]
        data_type = meta["data_type"]
        fmt = {
            "percent": False,
            "currency": "",
            "thousands": False,
            "decimals": 2 if data_type == "decimal" else 0,
        }
        label = meta["label"]
        pages = sorted({item["page"] for item in missing_items})
        page_label = ", ".join(str(page) for page in pages)
        groups.append(
            _build_group(
                kind="field",
                group_id=f"field:{key}",
                label=label,
                header=label,
                location=f"Numeric field - {label} (page {page_label})",
                data_type=data_type,
                fmt=fmt,
                known=known_by_key.get(key, []),
                missing_items=missing_items,
                base_meta={"key": key},
            )
        )
    return groups


def detect_missing_numeric_values(result: DocumentResult) -> list[dict[str, Any]]:
    """Find missing values in numeric table columns and numeric fields."""
    groups: list[dict[str, Any]] = []
    for page in result.pages:
        for table in page.tables:
            groups.extend(_detect_table_groups(page.page_number, table))
    groups.extend(_detect_field_groups(result))
    return groups


def _target_key(record: dict[str, Any]) -> tuple[Any, ...]:
    """Build a unique lookup key identifying a table cell or field imputation record."""
    if record.get("kind") == "table_cell":
        return (
            "table_cell",
            record.get("page"),
            record.get("table_id"),
            record.get("row"),
            record.get("column"),
        )
    return ("field", record.get("page"), record.get("key"))


def merge_imputations(
    existing: list[dict[str, Any]], new_records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Merge imputation record lists, letting newer entries overwrite matching targets."""
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for record in [*existing, *new_records]:
        if isinstance(record, dict):
            merged[_target_key(record)] = record
    return list(merged.values())


def _resolve_fill(
    fill: dict[str, Any],
    group: dict[str, Any],
    missing_entry: dict[str, Any],
) -> tuple[str, int | float, str, str, str]:
    """Validate a requested manual or statistical fill and return its formatted value and metadata."""
    method_value = fill.get("method")
    method_raw = str(method_value).strip().lower() if method_value is not None else ""
    value_present = "value" in fill and fill.get("value") is not None
    manual = method_raw == "manual" or (value_present and method_raw in {"", "manual"})

    if manual:
        raw = str(fill.get("value") if fill.get("value") is not None else "").strip()
        if not raw:
            raise ImputationError("Enter a value to fill manually.")
        parsed = parse_numeric(raw)
        if parsed is None:
            raise ImputationError(f"'{raw}' is not a numeric value.")
        rounded = _round_numeric(parsed, group["data_type"], group["format"])
        formatted = format_numeric(float(rounded), group["data_type"], group["format"])
        return (
            formatted,
            rounded,
            "manual",
            METHOD_LABELS["manual"],
            "Entered manually by the user.",
        )

    method = METHOD_ALIASES.get(method_raw, method_raw) or "recommended"
    if method not in AI_METHODS:
        raise ImputationError(f"Unknown fill method '{method_raw}'.")
    suggestion = next(
        (
            item
            for item in missing_entry.get("suggestions", [])
            if item.get("method") == method
        ),
        None,
    )
    if suggestion is None:
        raise ImputationError(
            f"{METHOD_LABELS.get(method, method)} is not available for this value."
        )
    return (
        str(suggestion["value"]),
        suggestion["numeric_value"],
        method,
        str(suggestion["label"]),
        str(suggestion["reason"]),
    )


def _find_page(result: DocumentResult, page_number: int):
    """Return the page matching page_number from a DocumentResult, or None."""
    return next(
        (page for page in result.pages if page.page_number == page_number),
        None,
    )


def apply_fills(
    result: DocumentResult, fills: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Apply approved manual or statistical fills to numeric missing values."""
    groups = detect_missing_numeric_values(result)
    table_groups: dict[tuple[int, str, int], dict[str, Any]] = {}
    field_groups: dict[str, dict[str, Any]] = {}
    for group in groups:
        if group["kind"] == "table_column":
            table_groups[
                (int(group["page"]), str(group["table_id"]), int(group["column"]))
            ] = group
        elif group["kind"] == "field":
            field_groups[str(group["key"])] = group

    applied: list[dict[str, Any]] = []
    seen_targets: set[tuple[Any, ...]] = set()

    for fill in fills:
        if not isinstance(fill, dict):
            raise ImputationError("Each fill must be an object.")
        kind = str(fill.get("kind") or "").strip().lower()
        if not kind:
            if "key" in fill and "table_id" not in fill and "column" not in fill:
                kind = "field"
            else:
                kind = "table_cell"

        if kind in {"table_cell", "table", "cell"}:
            try:
                page_number = int(fill.get("page"))
                row_index = int(fill.get("row"))
                column_index = int(fill.get("column"))
            except (TypeError, ValueError) as exc:
                raise ImputationError(
                    "A table fill needs page, row and column numbers."
                ) from exc
            table_id = str(fill.get("table_id") or "")
            page = _find_page(result, page_number)
            table = (
                next(
                    (item for item in page.tables if item.table_id == table_id),
                    None,
                )
                if page is not None
                else None
            )
            if page is None or table is None:
                raise ImputationError("The selected table was not found.")
            if not (0 <= row_index < len(table.rows)):
                raise ImputationError("The selected row is outside the table.")
            row = table.rows[row_index]
            if not (0 <= column_index < len(row.cells)):
                raise ImputationError("The selected column is outside the table.")
            cell = row.cells[column_index]
            if not is_missing_text(cell.text):
                raise ImputationError("The selected cell is not missing.")
            group = table_groups.get((page_number, table_id, column_index))
            if group is None:
                raise ImputationError(
                    "The selected column was not detected as missing numerical data."
                )
            missing_entry = next(
                (
                    item
                    for item in group["missing"]
                    if int(item["row"]) == row_index
                ),
                None,
            )
            if missing_entry is None:
                raise ImputationError("The selected cell is not a detected missing value.")
            target_key = ("table_cell", page_number, table_id, row_index, column_index)
            if target_key in seen_targets:
                raise ImputationError("The same cell was selected more than once.")
            seen_targets.add(target_key)
            formatted, numeric_value, method, method_label, reason = _resolve_fill(
                fill, group, missing_entry
            )
            original_value = cell.text
            cell.text = formatted
            applied.append(
                {
                    "kind": "table_cell",
                    "page": page_number,
                    "table_id": table_id,
                    "row": row_index,
                    "column": column_index,
                    "key": None,
                    "label": group["label"],
                    "location": group["location"],
                    "method": method,
                    "method_label": method_label,
                    "original_value": original_value,
                    "filled_value": formatted,
                    "numeric_value": numeric_value,
                    "source": (
                        "manual_user"
                        if method == "manual"
                        else "ai_assisted_statistics"
                    ),
                    "reason": reason,
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                }
            )
            continue

        if kind in {"field", "numeric_field"}:
            try:
                page_number = int(fill.get("page"))
            except (TypeError, ValueError) as exc:
                raise ImputationError("A field fill needs a page number.") from exc
            key = str(fill.get("key") or "")
            page = _find_page(result, page_number)
            field_value = (
                next((item for item in page.fields if item.key == key), None)
                if page is not None
                else None
            )
            if field_value is None:
                raise ImputationError(f"Field '{key}' was not found on page {page_number}.")
            if field_value.data_type not in NUMERIC_TYPES:
                raise ImputationError("Only numeric fields can use numerical fills.")
            if not _is_missing_field(field_value):
                raise ImputationError("The selected field is not missing.")
            group = field_groups.get(key)
            if group is None:
                raise ImputationError(
                    "The selected field was not detected as missing numerical data."
                )
            missing_entry = next(
                (
                    item
                    for item in group["missing"]
                    if int(item["page"]) == page_number
                ),
                None,
            )
            if missing_entry is None:
                raise ImputationError("The selected field is not a detected missing value.")
            target_key = ("field", page_number, key)
            if target_key in seen_targets:
                raise ImputationError("The same field was selected more than once.")
            seen_targets.add(target_key)
            formatted, numeric_value, method, method_label, reason = _resolve_fill(
                fill, group, missing_entry
            )
            original_value = field_value.raw_value or ""
            if field_value.data_type == "integer":
                field_value.value = round(float(numeric_value))
            else:
                field_value.value = float(numeric_value)
            if "imputed" not in field_value.flags:
                field_value.flags.append("imputed")
            if method == "manual" and "manually_edited" not in field_value.flags:
                field_value.flags.append("manually_edited")
            applied.append(
                {
                    "kind": "field",
                    "page": page_number,
                    "key": key,
                    "field_label": field_value.label,
                    "label": group["label"],
                    "location": group["location"],
                    "row": None,
                    "column": None,
                    "table_id": None,
                    "method": method,
                    "method_label": method_label,
                    "original_value": original_value,
                    "filled_value": formatted,
                    "numeric_value": numeric_value,
                    "source": (
                        "manual_user"
                        if method == "manual"
                        else "ai_assisted_statistics"
                    ),
                    "reason": reason,
                    "created_at": datetime.now().isoformat(timespec="seconds"),
                }
            )
            continue

        raise ImputationError(f"Unknown fill target kind '{kind}'.")

    return applied


def _imputations_path(data_dir: str | Path, job_id: str) -> Path:
    """Return the safe filesystem path for a job's imputations sidecar JSON file."""
    return safe_join(Path(data_dir), "results", f"{job_id}.imputations.json")


def load_imputations(data_dir: str | Path, job_id: str) -> list[dict[str, Any]]:
    """Load saved imputation records for a job, returning an empty list if missing or invalid."""
    try:
        path = _imputations_path(data_dir, job_id)
        if not path.is_file():
            return []
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnsafePathError):
        return []
    if not isinstance(payload, list):
        return []
    return [item for item in payload if isinstance(item, dict)]


def write_imputations(
    data_dir: str | Path, job_id: str, records: list[dict[str, Any]]
) -> Path | None:
    """Atomically save imputation records for a job, or delete the file if empty."""
    path = _imputations_path(data_dir, job_id)
    if not records:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(records, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def prune_stale_imputations(
    result: DocumentResult, records: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Drop fill markers whose stored value was manually changed afterwards."""
    kept: list[dict[str, Any]] = []
    for record in records:
        if record.get("kind") == "table_cell":
            page = _find_page(result, int(record.get("page") or 0))
            table = (
                next(
                    (
                        item
                        for item in page.tables
                        if item.table_id == record.get("table_id")
                    ),
                    None,
                )
                if page is not None
                else None
            )
            if table is None:
                continue
            row_index = int(record.get("row") if record.get("row") is not None else -1)
            column_index = int(
                record.get("column") if record.get("column") is not None else -1
            )
            if not (0 <= row_index < len(table.rows)):
                continue
            row = table.rows[row_index]
            if not (0 <= column_index < len(row.cells)):
                continue
            if row.cells[column_index].text == record.get("filled_value"):
                kept.append(record)
        elif record.get("kind") == "field":
            page = _find_page(result, int(record.get("page") or 0))
            if page is None:
                continue
            field_value = next(
                (item for item in page.fields if item.key == record.get("key")),
                None,
            )
            if field_value is None or "imputed" not in field_value.flags:
                continue
            current = parse_numeric(field_value.value)
            filled = parse_numeric(record.get("filled_value"))
            if current is not None and filled is not None and abs(current - filled) < 1e-9:
                kept.append(record)
    return kept
