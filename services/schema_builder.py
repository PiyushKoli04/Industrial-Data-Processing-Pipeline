from __future__ import annotations

import re
from collections import OrderedDict
from typing import Any

from schemas import (
    ColumnSource,
    ColumnSpec,
    DocumentResult,
    OutputSchema,
    SheetSpec,
    Table,
)
from services.validation import CoercionError, coerce_value

FIELD_TYPES = {"text", "integer", "decimal", "date", "boolean"}


def _slug(value: str, fallback: str = "column") -> str:
    """Normalize a string into a lowercase underscore-separated key."""
    cleaned = re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_")
    return cleaned[:64].strip("_") or fallback


def _unique_key(base: str, used: set[str]) -> str:
    """Return a unique column key by appending a numeric suffix if needed."""
    candidate = base[:64]
    counter = 2
    while candidate in used:
        suffix = f"_{counter}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate)
    return candidate


def _unique_header(base: str, used: set[str]) -> str:
    """Return a unique column header by appending a counter if needed."""
    candidate = base[:100]
    counter = 2
    while candidate.strip().lower() in used:
        suffix = f" ({counter})"
        candidate = f"{base[: 100 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate.strip().lower())
    return candidate


def _source_columns() -> list[ColumnSpec]:
    """Return the standard source_file and source_page columns."""
    return [
        ColumnSpec(
            key="source_file",
            header="Source File",
            type="text",
            source=ColumnSource(kind="blank"),
        ),
        ColumnSpec(
            key="source_page",
            header="Source Page",
            type="integer",
            source=ColumnSource(kind="blank"),
        ),
    ]


IDENTIFIER_SUFFIXES = ("_no", "_num", "_number", "_id", "_code", "_ref", "_reference")
IDENTIFIER_KEYS = {
    "id",
    "no",
    "number",
    "phone",
    "mobile",
    "zip",
    "postal_code",
    "roll",
    "roll_no",
}


def _is_identifier_header(key: str) -> bool:
    """Return True when a column key represents an identifier."""
    return (
        key in {"source_file", "source_page"}
        or key in IDENTIFIER_KEYS
        or key.endswith(IDENTIFIER_SUFFIXES)
    )


def _infer_table_type(header: str, values: list[str]) -> str:
    """Infer the column data type from its header and sample cell values."""
    key = _slug(header)
    if _is_identifier_header(key):
        return "text"
    if key in {"quantity", "qty", "count", "units", "pieces", "pcs"}:
        return "integer"

    samples = [value for value in values if value.strip()][:40]
    if not samples:
        return "text"

    if all(
        value.strip().lower() in {"true", "false", "yes", "no", "y", "n", "1", "0"}
        for value in samples
    ):
        return "boolean"
    if all(re.fullmatch(r"[-+]?\d+", value.replace(",", "").strip()) for value in samples):
        return "integer"
    if all(
        re.fullmatch(r"[-+]?\d+(?:\.\d+)?", value.replace(",", "").strip())
        for value in samples
    ):
        return "decimal"
    try:
        for value in samples:
            coerce_value(value, "date")
    except CoercionError:
        pass
    else:
        return "date"
    if any(token in key for token in ("price", "total", "amount", "tax", "cost", "balance")):
        return "decimal"
    return "text"


def _table_groups(result: DocumentResult) -> "OrderedDict[tuple[str, tuple[str, ...]], dict[str, Any]]":
    """Group extracted tables by id and header signature across pages."""
    groups: "OrderedDict[tuple[str, tuple[str, ...]], dict[str, Any]]" = OrderedDict()
    for page in result.pages:
        for table in page.tables:
            signature = (table.table_id, tuple(table.headers))
            group = groups.setdefault(
                signature,
                {
                    "table_id": table.table_id,
                    "headers": list(table.headers),
                    "values": [[] for _ in table.headers],
                    "sample": table,
                },
            )
            for row in table.rows:
                for index, cell in enumerate(row.cells):
                    if index < len(group["values"]):
                        group["values"][index].append(cell.text)
                # Keep every column aligned even when a row is short.
                for index in range(len(row.cells), len(group["values"])):
                    group["values"][index].append("")
    return groups


_GENERIC_HEADER_RE = re.compile(r"^(?:column|col|field)\s*\d+$", re.IGNORECASE)


def _header_is_suspicious(header: str) -> bool:
    """Return True for headers that look like missing labels or extracted values."""
    cleaned = (header or "").strip()
    if not cleaned or len(cleaned) > 60 or "\n" in cleaned:
        return True
    return bool(_GENERIC_HEADER_RE.fullmatch(cleaned) or ":" in cleaned)


def _clean_table_indices(headers: list[str], values: list[list[str]]) -> list[int]:
    """Pick the useful columns of a table for the simple review output.

    Empty columns, duplicate headers and placeholder/noisy headers such as
    ``Column 2`` or ``Invoice #: ...`` are dropped. If no header survives, keep
    non-empty columns so real data is not silently lost.
    """
    kept: list[int] = []
    seen: set[str] = set()
    for index, raw_header in enumerate(headers):
        header = (raw_header or "").strip()
        column_values = values[index] if index < len(values) else []
        if not any(str(value).strip() for value in column_values):
            continue
        if _header_is_suspicious(header):
            continue
        lowered = " ".join(header.lower().split())
        if lowered in seen:
            continue
        seen.add(lowered)
        kept.append(index)
    if kept:
        return kept
    fallback = [
        index
        for index in range(len(headers))
        if index < len(values)
        and any(str(value).strip() for value in values[index])
    ]
    return fallback or list(range(len(headers)))


def _score_table(
    headers: list[str], values: list[list[str]]
) -> tuple[float, bool, list[int]]:
    """Return a quality score, whether the table is strong, and kept columns."""
    if not headers:
        return 0.0, False, []
    indices = _clean_table_indices(headers, values)
    meaningful = sum(
        1 for index in indices if not _header_is_suspicious(headers[index])
    )
    row_count = max((len(values[index]) for index in indices), default=0)
    kept_cells = sum(len(values[index]) for index in indices)
    filled = sum(
        1
        for index in indices
        for value in values[index]
        if str(value).strip()
    )
    fill_ratio = filled / kept_cells if kept_cells else 0.0
    suspicious = sum(
        1 for header in headers if _header_is_suspicious((header or "").strip())
    )
    duplicate_headers = len(headers) - len(
        {(header or "").strip().lower() for header in headers}
    )

    score = (
        meaningful * 3.0
        + min(row_count, 100) * 1.5
        + min(filled, 500) * 0.3
        + fill_ratio * 8.0
        - suspicious * 1.5
        - duplicate_headers * 2.0
    )
    if len(indices) == 1:
        score -= 4.0
    if meaningful < 2:
        score -= 8.0
    # Spreadsheet-like tables with several clean headers, rows and mostly
    # filled cells are the main content of table-heavy documents.
    strong = (
        meaningful >= 2
        and row_count >= 1
        and fill_ratio >= 0.5
        and suspicious <= max(1, len(headers) // 3)
    )
    if strong:
        score += 3.0
    return score, strong, indices


def _field_has_value(field_value: Any) -> bool:
    """Return True if a field contains a non-empty value or raw text."""
    value = field_value.value
    if value is not None and not (isinstance(value, str) and not value.strip()):
        return True
    return bool(str(field_value.raw_value or "").strip())


def _field_groups(result: DocumentResult) -> OrderedDict[str, dict[str, Any]]:
    """Collect unique extracted fields with their label, type, and presence."""
    field_index: OrderedDict[str, dict[str, Any]] = OrderedDict()
    for page in result.pages:
        for field_value in page.fields:
            item = field_index.setdefault(
                field_value.key,
                {
                    "label": field_value.label or field_value.key,
                    "type": field_value.data_type,
                    "has_value": False,
                },
            )
            if item["type"] not in FIELD_TYPES:
                item["type"] = "text"
            item["has_value"] = bool(
                item["has_value"] or _field_has_value(field_value)
            )
    return field_index


def _table_sheet_name(
    table: Table, used_names: set[str], counter: int
) -> str:
    """Build a unique Excel sheet name for a table."""
    numeric = re.sub(r"\D", "", table.table_id or "")
    base = f"Table {numeric or counter}"
    candidate = base[:31]
    suffix = 2
    while candidate.strip().lower() in used_names:
        suffix_text = f" ({suffix})"
        candidate = f"{base[: 31 - len(suffix_text)]}{suffix_text}"
        suffix += 1
    used_names.add(candidate.strip().lower())
    return candidate


def _sheet_from_fields(
    field_index: OrderedDict[str, dict[str, Any]],
) -> SheetSpec | None:
    """Create a document-mode sheet specification from extracted fields."""
    if not field_index:
        return None
    valued = OrderedDict(
        (key, item) for key, item in field_index.items() if item["has_value"]
    )
    selected = valued or field_index

    used_keys: set[str] = set()
    used_headers: set[str] = set()
    columns = _source_columns()
    used_keys.update(column.key for column in columns)
    used_headers.update(column.header.lower() for column in columns)

    for key, item in selected.items():
        column_key = _unique_key(key, used_keys)
        label = str(item.get("label") or key).strip() or key
        header = _unique_header(label, used_headers)
        columns.append(
            ColumnSpec(
                key=column_key,
                header=header,
                type=item["type"],
                source=ColumnSource(kind="field", field_key=key),
            )
        )

    return SheetSpec(name="Extracted data", record_mode="document", columns=columns)


def _sheet_from_table(
    table_id: str,
    headers: list[str],
    values: list[list[str]],
    name: str,
    indices: list[int] | None = None,
) -> SheetSpec:
    """Create a page-mode sheet specification from a table group."""
    used_keys: set[str] = {"source_file", "source_page"}
    used_headers: set[str] = {"source file", "source page"}
    columns = _source_columns()

    selected = indices if indices is not None else list(range(len(headers)))
    for index in selected:
        raw_header = (headers[index] or "").strip() or f"Column {index + 1}"
        key_base = _slug(raw_header, f"column_{index + 1}")
        key = _unique_key(key_base, used_keys)
        display = _unique_header(raw_header, used_headers)
        column_values = values[index] if index < len(values) else []
        data_type = _infer_table_type(raw_header, column_values)
        columns.append(
            ColumnSpec(
                key=key,
                header=display,
                type=data_type,
                source=ColumnSource(
                    kind="table_column",
                    table_id=table_id,
                    header=raw_header,
                ),
            )
        )

    return SheetSpec(name=name, record_mode="page", columns=columns)


# Keep the best strong table(s) with comparable quality. Weak tables (layout
# grids, repeated headings or placeholder columns) are dropped entirely.
TABLE_KEEP_RATIO = 0.65


def suggest_schema(result: DocumentResult) -> OutputSchema | None:
    """Create a clean first-pass output schema from fields and main tables."""
    field_groups = _field_groups(result)
    field_sheet = _sheet_from_fields(field_groups) if field_groups else None
    has_useful_fields = any(item["has_value"] for item in field_groups.values())

    candidates: list[dict[str, Any]] = []
    for (table_id, headers), group in _table_groups(result).items():
        if not headers:
            continue
        values = group["values"]
        score, strong, indices = _score_table(list(headers), values)
        if not indices:
            continue
        candidates.append(
            {
                "table_id": table_id,
                "headers": list(headers),
                "values": values,
                "sample": group["sample"],
                "score": score,
                "strong": strong,
                "indices": indices,
                "row_count": max(
                    (len(values[index]) for index in indices), default=0
                ),
            }
        )

    chosen_tables: list[dict[str, Any]] = []
    strong_tables = [candidate for candidate in candidates if candidate["strong"]]
    if strong_tables:
        best_score = max(candidate["score"] for candidate in strong_tables)
        threshold = best_score * TABLE_KEEP_RATIO
        chosen_tables = [
            candidate
            for candidate in strong_tables
            if candidate["score"] >= threshold
        ]
    elif candidates:
        best_table = max(candidates, key=lambda candidate: candidate["score"])
        meaningful = sum(
            1
            for index in best_table["indices"]
            if not _header_is_suspicious(best_table["headers"][index])
        )
        if not has_useful_fields and meaningful >= 1 and best_table["row_count"] >= 1:
            chosen_tables = [best_table]
        elif has_useful_fields and meaningful >= 2 and best_table["row_count"] >= 2:
            chosen_tables = [best_table]

    sheets: list[SheetSpec] = []
    if field_sheet is not None and (has_useful_fields or not chosen_tables):
        sheets.append(field_sheet)

    used_names = {sheet.name.lower() for sheet in sheets}
    counter = 1
    for candidate in chosen_tables:
        name = _table_sheet_name(candidate["sample"], used_names, counter)
        sheets.append(
            _sheet_from_table(
                candidate["table_id"],
                candidate["headers"],
                candidate["values"],
                name,
                candidate["indices"],
            )
        )
        counter += 1

    if not sheets:
        return None
    return OutputSchema(sheets=sheets)
