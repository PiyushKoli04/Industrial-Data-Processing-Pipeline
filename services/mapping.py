from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

from schemas import BBox, DocumentResult, OutputSchema, PageResult, Table

SYSTEM_COLUMNS = {"source_file", "source_page"}


@dataclass
class MappedCell:
    value: Any
    raw_value: str | None = None
    source_page: int | None = None
    bbox: BBox | None = None
    confidence: float | None = None
    flags: list[str] = field(default_factory=list)


@dataclass
class MappedRecord:
    sheet_name: str
    row_number: int
    cells: dict[str, MappedCell] = field(default_factory=dict)


def _normalise_header(value: str) -> str:
    """Lowercase and collapse whitespace in a table header name."""
    return " ".join((value or "").strip().lower().split())


def _field_lookup(result: DocumentResult) -> dict[str, list[tuple[PageResult, Any]]]:
    """Index extracted fields by field key across all pages."""
    lookup: dict[str, list[tuple[PageResult, Any]]] = {}
    for page in result.pages:
        for field_value in page.fields:
            lookup.setdefault(field_value.key, []).append((page, field_value))
    return lookup


def _table_by_id(page: PageResult, table_id: str | None) -> Table | None:
    """Return the table matching table_id on a page, or None."""
    if not table_id:
        return None
    return next((table for table in page.tables if table.table_id == table_id), None)


def _table_row_cells(table: Table, row_index: int) -> dict[str, Any]:
    """Map normalised table headers to cell objects for a single row index."""
    if row_index < 0 or row_index >= len(table.rows):
        return {}
    row = table.rows[row_index]
    result: dict[str, Any] = {}
    for index, cell in enumerate(row.cells):
        if index < len(table.headers):
            result[_normalise_header(table.headers[index])] = cell
    return result


def _table_header_for_column(table: Table, header: str) -> int | None:
    """Return the index of the first table header matching header after normalisation."""
    wanted = _normalise_header(header)
    for index, candidate in enumerate(table.headers):
        if _normalise_header(candidate) == wanted:
            return index
    return None


def _join_table_values(values: list[str]) -> str | None:
    """Deduplicate non-empty cell values and join them with ' | '."""
    cleaned = []
    for value in values:
        text = (value or "").strip()
        if text and text not in cleaned:
            cleaned.append(text)
    return " | ".join(cleaned) if cleaned else None


def _build_cell(
    column: Any,
    record: MappedRecord,
    result: DocumentResult,
    page: PageResult | None,
    fields: dict[str, list[tuple[PageResult, Any]]],
    table_row: dict[str, Any] | None = None,
    table_missing: bool = False,
) -> MappedCell:
    """Resolve one output schema column into a MappedCell for a record."""
    if column.key == "source_file":
        return MappedCell(value=result.file_name, raw_value=result.file_name, confidence=1.0)
    if column.key == "source_page":
        page_number = page.page_number if page is not None else next(
            (candidate.page_number for candidate in result.pages),
            None,
        )
        return MappedCell(
            value=page_number,
            raw_value=str(page_number) if page_number is not None else None,
            source_page=page_number,
            confidence=1.0,
        )

    source = column.source
    if source.kind == "blank":
        return MappedCell(value=None)
    if source.kind == "constant":
        raw = str(source.value) if source.value is not None else None
        return MappedCell(value=source.value, raw_value=raw, confidence=1.0)
    if source.kind == "field":
        candidates = fields.get(source.field_key or "")
        if not candidates:
            return MappedCell(value=None, flags=["missing"])
        if page is not None:
            selected = next(
                (
                    (candidate_page, field_value)
                    for candidate_page, field_value in candidates
                    if candidate_page.page_number == page.page_number
                ),
                None,
            )
            if selected is None:
                return MappedCell(value=None, flags=["missing"])
        else:
            selected = min(candidates, key=lambda item: item[0].page_number)
        candidate_page, field_value = selected
        manually_edited = "manually_edited" in field_value.flags
        if manually_edited:
            value = field_value.value
        else:
            value = (
                field_value.value
                if field_value.value is not None
                else field_value.raw_value
            )
        flags = list(field_value.flags)
        if manually_edited and value is None:
            flags.append("cleared")
        return MappedCell(
            value=value,
            raw_value=field_value.raw_value,
            source_page=candidate_page.page_number,
            bbox=field_value.source.bbox if field_value.source is not None else None,
            confidence=field_value.confidence,
            flags=flags,
        )

    if source.kind == "table_column":
        if table_row is None:
            return MappedCell(value=None, flags=["missing_table"] if table_missing else ["missing"])
        cell = table_row.get(_normalise_header(source.header or ""))
        if cell is None:
            return MappedCell(value=None, flags=["missing_column"])
        text = (cell.text or "").strip()
        return MappedCell(
            value=text or None,
            raw_value=text or None,
            source_page=page.page_number if page is not None else None,
            bbox=cell.bbox,
            confidence=cell.confidence,
        )

    return MappedCell(value=None, flags=["unsupported_source"])


def _document_records(
    result: DocumentResult,
    schema: OutputSchema,
) -> dict[str, list[MappedRecord]]:
    """Build a single summary row per document-mode sheet, joining multi-row table values."""
    fields = _field_lookup(result)
    output: dict[str, list[MappedRecord]] = {}
    all_tables = [table for page in result.pages for table in page.tables]

    for sheet in schema.sheets:
        record = MappedRecord(sheet_name=sheet.name, row_number=1)
        for column in sheet.columns:
            if column.source.kind == "table_column":
                matching_tables = [
                    (page, table)
                    for page in result.pages
                    for table in page.tables
                    if table.table_id == column.source.table_id
                ]
                values: list[str] = []
                confidence: float | None = None
                source_page: int | None = None
                source_bbox: BBox | None = None
                matched_header = False
                for page, table in matching_tables:
                    header_index = _table_header_for_column(
                        table, column.source.header or ""
                    )
                    if header_index is None:
                        continue
                    matched_header = True
                    if source_page is None:
                        source_page = page.page_number
                    for row in table.rows:
                        if header_index < len(row.cells):
                            cell = row.cells[header_index]
                            values.append(cell.text)
                            if source_bbox is None and (cell.text or "").strip():
                                source_bbox = cell.bbox
                            if (
                                confidence is None
                                and cell.confidence is not None
                            ):
                                confidence = cell.confidence
                if not matching_tables:
                    flags = ["missing_table"]
                elif not matched_header:
                    flags = ["missing_column"]
                else:
                    flags = ["multiple_table_rows"] if len(values) > 1 else []
                record.cells[column.key] = MappedCell(
                    value=_join_table_values(values),
                    raw_value=None,
                    source_page=source_page,
                    bbox=source_bbox,
                    confidence=confidence,
                    flags=flags,
                )
            else:
                record.cells[column.key] = _build_cell(
                    column, record, result, None, fields
                )
        output[sheet.name] = [record]
    return output


def build_records(
    result: DocumentResult,
    schema: OutputSchema,
) -> dict[str, list[MappedRecord]]:
    """Expand a result through the output schema.

    ``document`` sheets produce one row. ``page`` sheets produce one row per
    page; when they contain table-column sources they expand to one row per
    table row so line items are preserved.
    """
    fields = _field_lookup(result)
    output: dict[str, list[MappedRecord]] = {}

    for sheet in schema.sheets:
        records: list[MappedRecord] = []
        table_columns = [
            column for column in sheet.columns if column.source.kind == "table_column"
        ]

        if sheet.record_mode == "document":
            output.update(_document_records(result, OutputSchema(sheets=[sheet])))
            continue

        for page in result.pages:
            if table_columns:
                table_ids = {
                    column.source.table_id
                    for column in table_columns
                    if column.source.table_id
                }
                tables = {
                    table.table_id: table
                    for table in page.tables
                    if table.table_id in table_ids
                }
                max_rows = max(
                    (len(table.rows) for table in tables.values()),
                    default=0,
                )
                if max_rows == 0:
                    record = MappedRecord(
                        sheet_name=sheet.name,
                        row_number=len(records) + 1,
                    )
                    for column in sheet.columns:
                        record.cells[column.key] = _build_cell(
                            column,
                            record,
                            result,
                            page,
                            fields,
                            table_missing=bool(table_ids),
                        )
                    records.append(record)
                    continue

                for row_index in range(max_rows):
                    record = MappedRecord(
                        sheet_name=sheet.name,
                        row_number=len(records) + 1,
                    )
                    for column in sheet.columns:
                        cell = None
                        if column.source.kind == "table_column":
                            table = tables.get(column.source.table_id or "")
                            if table is not None:
                                row_cells = _table_row_cells(table, row_index)
                                cell = _build_cell(
                                    column,
                                    record,
                                    result,
                                    page,
                                    fields,
                                    table_row=row_cells,
                                )
                            else:
                                cell = MappedCell(value=None, flags=["missing_table"])
                        else:
                            cell = _build_cell(column, record, result, page, fields)
                        record.cells[column.key] = cell
                    records.append(record)
            else:
                record = MappedRecord(
                    sheet_name=sheet.name,
                    row_number=len(records) + 1,
                )
                for column in sheet.columns:
                    record.cells[column.key] = _build_cell(
                        column, record, result, page, fields
                    )
                records.append(record)

        if not result.pages:
            records.append(MappedRecord(sheet_name=sheet.name, row_number=1))
        output[sheet.name] = records

    return output
