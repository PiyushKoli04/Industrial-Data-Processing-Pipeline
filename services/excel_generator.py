from __future__ import annotations

from collections.abc import Iterable
from datetime import date, datetime
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.comments import Comment
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

from schemas import DocumentResult, OutputSchema

HEADER_FILL = PatternFill("solid", fgColor="B3A0FF")
HEADER_FONT = Font(bold=True, color="0E1019")
ERROR_FILL = PatternFill("solid", fgColor="FFDCDC")
WARNING_FILL = PatternFill("solid", fgColor="FFE1B5")
LOW_FILL = PatternFill("solid", fgColor="FFE1B5")
IMPUTED_FILL = PatternFill("solid", fgColor="DFF3E5")
THIN_BORDER = Border(bottom=Side(style="thin", color="D9D8DF"))

NUMBER_FORMATS = {
    "text": "@",
    "integer": "#,##0",
    "decimal": "#,##0.00",
    "date": "yyyy-mm-dd",
    "boolean": "General",
}


def _display_length(value: Any) -> int:
    """Return the approximate rendered character width of a cell value."""
    if value is None:
        return 0
    if isinstance(value, (date, datetime)):
        return 10
    return len(str(value))


def _excel_value(value: Any, data_type: str) -> Any:
    """Convert a mapped cell value into the Python type expected by openpyxl."""
    if value is None or value == "":
        return None
    if data_type == "text":
        return str(value)
    if data_type == "integer":
        return int(value)
    if data_type == "decimal":
        return float(value)
    if data_type == "boolean":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in {"true", "yes", "1", "y"}
    if data_type == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        text = str(value).strip()
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return text
    return value


def _write_header(sheet, headers: Iterable[str]) -> None:
    """Write and style the header row at row 1 of a worksheet."""
    for index, header in enumerate(headers, start=1):
        cell = sheet.cell(row=1, column=index, value=header)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = Alignment(vertical="center", wrap_text=True)
        cell.border = THIN_BORDER
    sheet.row_dimensions[1].height = 28


def _set_widths(sheet, headers: list[str], rows: list[list[Any]]) -> None:
    """Auto-size worksheet column widths clamped between 10 and 48 characters."""
    for index, header in enumerate(headers, start=1):
        lengths = [_display_length(header)]
        for row in rows:
            if index - 1 < len(row):
                lengths.append(_display_length(row[index - 1]))
        width = max(10, min(48, max(lengths) + 3))
        sheet.column_dimensions[get_column_letter(index)].width = width


def _issue_maps(report: dict[str, Any]) -> tuple[dict[tuple[str, int, str], list[dict[str, Any]]], list[dict[str, Any]]]:
    """Index validation issues by (sheet, row, column_key) and return the flat list."""
    by_cell: dict[tuple[str, int, str], list[dict[str, Any]]] = {}
    all_issues: list[dict[str, Any]] = []
    for issue in report.get("issues", []):
        all_issues.append(issue)
        key = (issue.get("sheet"), issue.get("row"), issue.get("column_key"))
        by_cell.setdefault(key, []).append(issue)
    return by_cell, all_issues


def _render_sheet(
    workbook: Workbook,
    sheet_spec,
    records: list[dict[str, Any]],
    issue_map: dict[tuple[str, int, str], list[dict[str, Any]]],
    low_confidence_threshold: float,
) -> None:
    """Populate a single data worksheet with values, formats, highlights, and comments."""
    sheet = workbook.create_sheet(title=sheet_spec.name)
    headers = [column.header for column in sheet_spec.columns]
    _write_header(sheet, headers)

    display_rows: list[list[Any]] = []
    for record in records:
        values: list[Any] = []
        for column_index, column in enumerate(sheet_spec.columns, start=1):
            cell_info = record.get("cells", {}).get(column.key, {})
            value = cell_info.get("value")
            excel_value = _excel_value(value, column.type)
            values.append(excel_value)
            cell = sheet.cell(row=record["row"] + 1, column=column_index, value=excel_value)

            if column.type == "text":
                cell.number_format = NUMBER_FORMATS["text"]
            elif excel_value is not None:
                cell.number_format = NUMBER_FORMATS.get(column.type, "General")

            issues = issue_map.get((sheet_spec.name, record["row"], column.key), [])
            confidence = cell_info.get("confidence")
            if any(issue.get("severity") == "error" for issue in issues):
                cell.fill = ERROR_FILL
            elif issues or (
                confidence is not None
                and confidence < low_confidence_threshold
                and value is not None
            ):
                cell.fill = WARNING_FILL

            notes = [issue.get("message", "") for issue in issues if issue.get("message")]
            if confidence is not None and confidence < low_confidence_threshold:
                notes.append(f"OCR confidence {round(confidence * 100)}%")
            if notes:
                cell.comment = Comment("\n".join(dict.fromkeys(notes)), "DocuSheet")

        display_rows.append(values)

    last_row = max(1, len(records) + 1)
    last_column = max(1, len(sheet_spec.columns))
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(last_column)}{last_row}"
    _set_widths(sheet, headers, display_rows)


def _review_sheet_name(workbook: Workbook, schema: OutputSchema) -> str:
    """Choose a unique name for the Review Required worksheet."""
    used = {sheet.name.strip().lower() for sheet in schema.sheets}
    candidate = "Review Required"
    counter = 2
    while candidate.lower() in used:
        candidate = f"Review Required {counter}"
        counter += 1
    return candidate


def _unique_sheet_name(workbook: Workbook, base: str) -> str:
    """Return a sheet title derived from base that does not collide with existing sheets."""
    used = {title.strip().lower() for title in workbook.sheetnames}
    candidate = base
    counter = 2
    while candidate.lower() in used:
        candidate = f"{base} {counter}"
        counter += 1
    return candidate


def _render_imputation_sheet(
    workbook: Workbook,
    result: DocumentResult,
    imputations: list[dict[str, Any]],
) -> None:
    """Append an audit worksheet listing all manually or statistically filled values."""
    sheet = workbook.create_sheet(title=_unique_sheet_name(workbook, "Filled Values"))
    headers = [
        "Source File",
        "Page",
        "Location",
        "Method",
        "Source",
        "Original Value",
        "Filled Value",
        "Reason",
        "Applied At",
    ]
    _write_header(sheet, headers)

    rows: list[list[Any]] = []
    for record in imputations:
        if record.get("kind") == "table_cell":
            fallback = (
                f"Table {record.get('table_id')} - row "
                f"{int(record.get('row') or 0) + 1} - column "
                f"{int(record.get('column') or 0) + 1}"
            )
        else:
            fallback = (
                f"{record.get('field_label') or record.get('key') or 'Field'} "
                f"(page {record.get('page')})"
            )
        source = (
            "Manual entry"
            if record.get("source") == "manual_user"
            else "AI-assisted statistics"
        )
        row = [
            result.file_name,
            record.get("page"),
            record.get("location") or fallback,
            record.get("method_label") or record.get("method"),
            source,
            record.get("original_value"),
            record.get("filled_value"),
            record.get("reason"),
            record.get("created_at"),
        ]
        rows.append(row)
        sheet.append(row)
        sheet.cell(row=sheet.max_row, column=7).fill = IMPUTED_FILL

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = (
        f"A1:{get_column_letter(len(headers))}{max(1, len(rows) + 1)}"
    )
    _set_widths(sheet, headers, rows)


def _render_review_sheet(
    workbook: Workbook,
    result: DocumentResult,
    issues: list[dict[str, Any]],
    schema: OutputSchema,
) -> None:
    """Append a Review Required worksheet detailing validation issues if any exist."""
    if not issues:
        return
    sheet = workbook.create_sheet(title=_review_sheet_name(workbook, schema))
    headers = [
        "Source File",
        "Page",
        "Sheet",
        "Row",
        "Column",
        "Raw Value",
        "Normalized Value",
        "Confidence",
        "Reason",
    ]
    _write_header(sheet, headers)

    rows: list[list[Any]] = []
    for issue in issues:
        confidence = issue.get("confidence")
        row = [
            result.file_name,
            issue.get("page"),
            issue.get("sheet"),
            issue.get("row"),
            issue.get("column_header") or issue.get("column_key") or "Record",
            issue.get("raw_value"),
            issue.get("value"),
            round(float(confidence), 4) if confidence is not None else None,
            issue.get("message") or issue.get("reason"),
        ]
        rows.append(row)
        sheet.append(row)
        row_number = sheet.max_row
        for column_index in range(1, len(headers) + 1):
            cell = sheet.cell(row=row_number, column=column_index)
            if issue.get("severity") == "error":
                cell.fill = ERROR_FILL
            elif issue.get("severity") == "warning":
                cell.fill = WARNING_FILL
        sheet.cell(row=row_number, column=8).number_format = "0.0%"

    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = f"A1:{get_column_letter(len(headers))}{max(1, len(rows) + 1)}"
    _set_widths(sheet, headers, rows)


def build_workbook(
    result: DocumentResult,
    schema: OutputSchema,
    report: dict[str, Any],
    low_confidence_threshold: float = 0.75,
) -> Workbook:
    """Build an in-memory openpyxl workbook containing data, review, and imputation sheets."""
    workbook = Workbook()
    workbook.remove(workbook.active)
    workbook.properties.title = f"{result.file_name} export"
    workbook.properties.creator = "DocuSheet"

    issue_map, all_issues = _issue_maps(report)
    records_by_sheet: dict[str, list[dict[str, Any]]] = {}
    for record in report.get("records", []):
        records_by_sheet.setdefault(record["sheet"], []).append(record)

    for sheet_spec in schema.sheets:
        _render_sheet(
            workbook,
            sheet_spec,
            records_by_sheet.get(sheet_spec.name, []),
            issue_map,
            low_confidence_threshold,
        )

    _render_review_sheet(workbook, result, all_issues, schema)
    imputations = report.get("imputations") or []
    if imputations:
        _render_imputation_sheet(workbook, result, imputations)
    return workbook


def export_workbook(
    path: Path,
    result: DocumentResult,
    schema: OutputSchema,
    report: dict[str, Any],
    low_confidence_threshold: float = 0.75,
) -> Path:
    """Atomically write the generated Excel workbook to the target path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    workbook = build_workbook(result, schema, report, low_confidence_threshold)
    try:
        workbook.save(temporary)
    finally:
        workbook.close()
    temporary.replace(path)
    return path
