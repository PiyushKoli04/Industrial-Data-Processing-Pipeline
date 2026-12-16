from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from dateutil import parser as date_parser

from schemas import DocumentResult, OutputSchema

TRUE_VALUES = {"true", "yes", "y", "1", "on", "checked"}
FALSE_VALUES = {"false", "no", "n", "0", "off", "unchecked"}
IDENTIFIER_SUFFIXES = ("_no", "_num", "_number", "_id", "_code", "_ref", "_reference")
IDENTIFIER_KEYS = {
    "id",
    "no",
    "number",
    "invoice_no",
    "invoice_number",
    "receipt_no",
    "receipt_number",
    "roll_no",
    "roll_number",
    "student_id",
    "phone",
    "mobile",
    "zip",
    "postal_code",
}


class CoercionError(ValueError):
    """A raw value cannot be represented as the requested column type."""


@dataclass
class ValidationIssue:
    sheet: str
    row: int | None
    column_key: str
    column_header: str
    message: str
    severity: str = "error"
    page: int | None = None
    raw_value: Any = None
    value: Any = None
    confidence: float | None = None
    reason: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "sheet": self.sheet,
            "row": self.row,
            "column_key": self.column_key,
            "column_header": self.column_header,
            "message": self.message,
            "severity": self.severity,
            "page": self.page,
            "raw_value": self.raw_value,
            "value": self.value,
            "confidence": self.confidence,
            "reason": self.reason or self.message,
        }


@dataclass
class ValidationReport:
    records: list[dict[str, Any]] = field(default_factory=list)
    issues: list[dict[str, Any]] = field(default_factory=list)

    @property
    def error_count(self) -> int:
        return sum(1 for issue in self.issues if issue["severity"] == "error")


    @property
    def warning_count(self) -> int:
        return sum(1 for issue in self.issues if issue["severity"] == "warning")

    def summary(self) -> dict[str, Any]:
        errors = self.error_count
        warnings = self.warning_count
        return {
            "records": len(self.records),
            "errors": errors,
            "warnings": warnings,
            "review_required": bool(errors or warnings),
        }


def _clean_number_text(raw: Any) -> str:
    text = str(raw).strip()
    if not text:
        raise CoercionError("The value is empty.")
    negative = text.startswith("(") and text.endswith(")")
    if negative:
        text = text[1:-1]
    text = (
        text.replace(",", "")
        .replace(" ", "")
        .replace("\u00a0", "")
        .replace("₹", "")
        .replace("$", "")
        .replace("€", "")
        .replace("£", "")
        .replace("¥", "")
    )
    text = text.strip()
    if negative:
        text = f"-{text}"
    match = re.fullmatch(r"[-+]?\d+(?:\.\d+)?", text)
    if match is None:
        raise CoercionError(f"'{raw}' is not a number.")
    return text


def coerce_value(value: Any, data_type: str, dayfirst: bool = True) -> Any:
    """Return a normalized value for a column type or raise CoercionError."""
    if value is None:
        return None
    if data_type == "text":
        text = str(value).strip()
        return text if text else None

    if isinstance(value, (date, datetime)) and data_type != "date":
        value = value.isoformat()

    if data_type == "integer":
        if isinstance(value, bool):
            return 1 if value else 0
        if isinstance(value, int):
            return value
        cleaned = _clean_number_text(value)
        if "." in cleaned:
            number = float(cleaned)
            if not number.is_integer():
                raise CoercionError(f"'{value}' is not a whole number.")
            return int(number)
        return int(cleaned)

    if data_type == "decimal":
        if isinstance(value, bool):
            return 1.0 if value else 0.0
        if isinstance(value, (int, float)):
            return float(value)
        return float(_clean_number_text(value))

    if data_type == "boolean":
        if isinstance(value, bool):
            return value
        text = str(value).strip().lower()
        if text in TRUE_VALUES:
            return True
        if text in FALSE_VALUES:
            return False
        raise CoercionError(f"'{value}' is not a yes/no value.")

    if data_type == "date":
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        text = str(value).strip()
        if not text:
            raise CoercionError("The value is empty.")
        iso_match = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", text)
        try:
            if iso_match is not None:
                parsed = date(
                    int(iso_match.group(1)),
                    int(iso_match.group(2)),
                    int(iso_match.group(3)),
                )
            else:
                parsed = date_parser.parse(text, dayfirst=dayfirst).date()
        except (ValueError, OverflowError) as exc:
            raise CoercionError(f"'{value}' is not a recognised date.") from exc
        if not 1900 <= parsed.year <= 2100:
            raise CoercionError(f"'{value}' is outside the supported date range.")
        return parsed

    raise CoercionError(f"Unsupported column type '{data_type}'.")


_DATE_TEXT = re.compile(
    r"^(\d{1,2})\s*[/\-.\\]\s*(\d{1,2})(?:\s*[/\-.\\]\s*\d{2,4})?$"
)


def _infer_dayfirst(records: list[Any], column_key: str) -> bool:
    """Choose date order from a column's values.

    ``9/12`` alone is ambiguous. When every first component is a valid month
    and a later second component is greater than 12, the column can only be
    month-first (as in a US ledger running 9/12 through 9/19).
    """
    firsts: list[int] = []
    seconds: list[int] = []
    for record in records:
        cell = record.cells.get(column_key)
        if cell is None:
            continue
        raw = cell.value if cell.value is not None else cell.raw_value
        if raw is None:
            continue
        match = _DATE_TEXT.match(str(raw).strip())
        if match is None:
            continue
        firsts.append(int(match.group(1)))
        seconds.append(int(match.group(2)))
    if len(firsts) < 2:
        return True
    return not (
        all(1 <= first <= 12 for first in firsts)
        and any(second > 12 for second in seconds)
    )


def normalise_field_value(value: Any, data_type: str) -> Any:
    """FieldValue only accepts JSON scalar types, so dates become ISO text."""
    normalized = coerce_value(value, data_type)
    if isinstance(normalized, date):
        return normalized.isoformat()
    return normalized


def _identifier_key(key: str) -> bool:
    return key in IDENTIFIER_KEYS or key.endswith(IDENTIFIER_SUFFIXES)


def validate_result(
    result: DocumentResult,
    schema: OutputSchema,
    low_confidence_threshold: float = 0.75,
) -> ValidationReport:
    """Map a result through a schema, normalize values and collect review flags."""
    from services.mapping import build_records

    report = ValidationReport()
    mapped_by_sheet = build_records(result, schema)

    for sheet in schema.sheets:
        columns = {column.key: column for column in sheet.columns}
        sheet_records = mapped_by_sheet.get(sheet.name, [])
        dayfirst_by_column = {
            column.key: _infer_dayfirst(sheet_records, column.key)
            for column in sheet.columns
            if column.type == "date"
        }

        for record in sheet_records:
            cells: dict[str, Any] = {}
            row_issues: list[ValidationIssue] = []

            for column in sheet.columns:
                mapped = record.cells.get(column.key)
                raw_value = mapped.raw_value if mapped is not None else None
                flags = list(mapped.flags) if mapped is not None else []
                confidence = mapped.confidence if mapped is not None else None
                page = mapped.source_page if mapped is not None else None
                if mapped is not None and mapped.value is not None:
                    source_value = mapped.value
                elif mapped is not None and "cleared" in flags:
                    source_value = None
                else:
                    source_value = raw_value

                if source_value is None and column.source.kind == "blank":
                    normalized = None
                    error = None
                else:
                    try:
                        normalized = coerce_value(
                            source_value,
                            column.type,
                            dayfirst=dayfirst_by_column.get(column.key, True),
                        )
                        error = None
                    except CoercionError as exc:
                        normalized = None
                        error = str(exc)
                if isinstance(normalized, date):
                    normalized = normalized.isoformat()

                if column.required and (normalized is None or normalized == ""):
                    row_issues.append(
                        ValidationIssue(
                            sheet=sheet.name,
                            row=record.row_number,
                            column_key=column.key,
                            column_header=column.header,
                            message="Required value is missing.",
                            severity="error",
                            page=page,
                            raw_value=raw_value,
                            value=normalized,
                            confidence=confidence,
                        )
                    )
                    if "missing" not in flags:
                        flags.append("missing")

                if error is not None:
                    row_issues.append(
                        ValidationIssue(
                            sheet=sheet.name,
                            row=record.row_number,
                            column_key=column.key,
                            column_header=column.header,
                            message=error,
                            severity="error",
                            page=page,
                            raw_value=raw_value,
                            value=normalized,
                            confidence=confidence,
                        )
                    )
                    if "invalid_type" not in flags:
                        flags.append("invalid_type")

                if (
                    normalized is not None
                    and normalized != ""
                    and confidence is not None
                    and confidence < low_confidence_threshold
                ):
                    row_issues.append(
                        ValidationIssue(
                            sheet=sheet.name,
                            row=record.row_number,
                            column_key=column.key,
                            column_header=column.header,
                            message=(
                                f"Low confidence ({round(confidence * 100)}%). "
                                "Check the source value."
                            ),
                            severity="warning",
                            page=page,
                            raw_value=raw_value,
                            value=normalized,
                            confidence=confidence,
                            reason="low_confidence",
                        )
                    )
                    if "low_confidence" not in flags:
                        flags.append("low_confidence")

                for flag in flags:
                    if flag in {"missing_table", "missing_column"}:
                        message = (
                            "The mapped table was not found on this page."
                            if flag == "missing_table"
                            else "The mapped table column was not found."
                        )
                        row_issues.append(
                            ValidationIssue(
                                sheet=sheet.name,
                                row=record.row_number,
                                column_key=column.key,
                                column_header=column.header,
                                message=message,
                                severity="warning",
                                page=page,
                                raw_value=raw_value,
                                value=normalized,
                                confidence=confidence,
                                reason=flag,
                            )
                        )

                cells[column.key] = {
                    "column_key": column.key,
                    "header": column.header,
                    "type": column.type,
                    "value": normalized,
                    "raw_value": raw_value,
                    "source_page": page,
                    "bbox": (
                        list(mapped.bbox)
                        if mapped is not None and mapped.bbox is not None
                        else None
                    ),
                    "confidence": confidence,
                    "flags": sorted(set(flags)),
                    "error": error,
                }

            report.records.append(
                {
                    "sheet": sheet.name,
                    "row": record.row_number,
                    "cells": cells,
                }
            )
            report.issues.extend(issue.as_dict() for issue in row_issues)

    _flag_duplicates(report, schema)
    return report


def _flag_duplicates(report: ValidationReport, schema: OutputSchema) -> None:
    """Flag duplicate records and repeated identifier values (never block export)."""
    by_sheet_rows: dict[str, list[dict[str, Any]]] = {}
    for record in report.records:
        by_sheet_rows.setdefault(record["sheet"], []).append(record)

    duplicate_rows: set[tuple[str, int]] = set()
    identifier_duplicates: dict[
        tuple[str, str], dict[str, list[int]]
    ] = {}

    sheets = {sheet.name: sheet for sheet in schema.sheets}
    for sheet_name, records in by_sheet_rows.items():
        sheet = sheets.get(sheet_name)
        if sheet is None:
            continue

        seen: dict[tuple[Any, ...], int] = {}
        for record in records:
            values = tuple(
                record["cells"].get(column.key, {}).get("value")
                for column in sheet.columns
                if column.source.kind not in {"blank", "constant"}
                and column.key not in {"source_file", "source_page"}
            )
            meaningful = [value for value in values if value not in (None, "")]
            if len(meaningful) >= 2:
                if values in seen:
                    duplicate_rows.add((sheet_name, record["row"]))
                    duplicate_rows.add((sheet_name, seen[values]))
                else:
                    seen[values] = record["row"]

            for column in sheet.columns:
                if not _identifier_key(column.key):
                    continue
                value = record["cells"].get(column.key, {}).get("value")
                if value in (None, ""):
                    continue
                key = (sheet_name, column.key)
                normalized = str(value).strip().casefold()
                identifier_duplicates.setdefault(key, {}).setdefault(
                    normalized, []
                ).append(record["row"])

    for record in report.records:
        sheet_name = record["sheet"]
        if (sheet_name, record["row"]) in duplicate_rows:
            report.issues.append(
                ValidationIssue(
                    sheet=sheet_name,
                    row=record["row"],
                    column_key="",
                    column_header="",
                    message="This record duplicates another row.",
                    severity="warning",
                    reason="duplicate_record",
                ).as_dict()
            )

    for (sheet_name, column_key), values in identifier_duplicates.items():
        rows = sorted(
            {
                row
                for value_rows in values.values()
                if len(value_rows) > 1
                for row in value_rows
            }
        )
        if not rows:
            continue
        sheet = sheets[sheet_name]
        column = next((item for item in sheet.columns if item.key == column_key), None)
        if column is None:
            continue
        for row_number in rows:
            record = next(
                item
                for item in report.records
                if item["sheet"] == sheet_name and item["row"] == row_number
            )
            cell = record["cells"][column_key]
            if "duplicate_value" not in cell["flags"]:
                cell["flags"].append("duplicate_value")
            report.issues.append(
                ValidationIssue(
                    sheet=sheet_name,
                    row=row_number,
                    column_key=column_key,
                    column_header=column.header,
                    message=f"'{column.header}' repeats on more than one row.",
                    severity="warning",
                    raw_value=cell.get("raw_value"),
                    value=cell.get("value"),
                    confidence=cell.get("confidence"),
                    reason="duplicate_value",
                ).as_dict()
            )
