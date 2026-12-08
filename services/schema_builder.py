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
    cleaned = re.sub(r"[^a-z0-9]+", "_", (value or "").lower()).strip("_")
    return cleaned[:64].strip("_") or fallback


def _unique_key(base: str, used: set[str]) -> str:
    candidate = base[:64]
    counter = 2
    while candidate in used:
        suffix = f"_{counter}"
        candidate = f"{base[: 64 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate)
    return candidate


def _unique_header(base: str, used: set[str]) -> str:
    candidate = base[:100]
    counter = 2
    while candidate.strip().lower() in used:
        suffix = f" ({counter})"
        candidate = f"{base[: 100 - len(suffix)]}{suffix}"
        counter += 1
    used.add(candidate.strip().lower())
    return candidate


def _source_columns() -> list[ColumnSpec]:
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
    return (
        key in {"source_file", "source_page"}
        or key in IDENTIFIER_KEYS
        or key.endswith(IDENTIFIER_SUFFIXES)
    )


def _infer_table_type(header: str, values: list[str]) -> str:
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
    return groups


def _table_sheet_name(
    table: Table, used_names: set[str], counter: int
) -> str:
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


def _sheet_from_fields(result: DocumentResult) -> SheetSpec | None:
    field_index: "OrderedDict[str, dict[str, Any]]" = OrderedDict()
    for page in result.pages:
        for field_value in page.fields:
            item = field_index.setdefault(
                field_value.key,
                {
                    "label": field_value.label,
                    "type": field_value.data_type,
                },
            )
            if item["type"] not in FIELD_TYPES:
                item["type"] = "text"

    if not field_index:
        return None

    used_keys: set[str] = set()
    used_headers: set[str] = set()
    columns = _source_columns()
    used_keys.update(column.key for column in columns)
    used_headers.update(column.header.lower() for column in columns)

    for key, item in field_index.items():
        column_key = _unique_key(key, used_keys)
        header = _unique_header(item["label"], used_headers)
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
) -> SheetSpec:
    used_keys: set[str] = {"source_file", "source_page"}
    used_headers: set[str] = {"source file", "source page"}
    columns = _source_columns()

    for index, header in enumerate(headers):
        raw_header = (header or "").strip() or f"Column {index + 1}"
        key_base = _slug(raw_header, f"column_{index + 1}")
        key = _unique_key(key_base, used_keys)
        display = _unique_header(raw_header, used_headers)
        data_type = _infer_table_type(raw_header, values[index] if index < len(values) else [])
        columns.append(
            ColumnSpec(
                key=key,
                header=display,
                type=data_type,
                source=ColumnSource(
                    kind="table_column",
                    table_id=table_id,
                    header=header,
                ),
            )
        )

    return SheetSpec(name=name, record_mode="page", columns=columns)


def suggest_schema(result: DocumentResult) -> OutputSchema | None:
    """Create a first-pass output schema from extracted fields and tables."""
    sheets: list[SheetSpec] = []
    field_sheet = _sheet_from_fields(result)
    if field_sheet is not None:
        sheets.append(field_sheet)

    used_names = {sheet.name.lower() for sheet in sheets}
    counter = 1
    for (table_id, headers), group in _table_groups(result).items():
        if not headers:
            continue
        sample: Table = group["sample"]
        name = _table_sheet_name(sample, used_names, counter)
        sheets.append(
            _sheet_from_table(
                table_id,
                list(headers),
                group["values"],
                name,
            )
        )
        counter += 1

    if not sheets:
        return None
    return OutputSchema(sheets=sheets)
