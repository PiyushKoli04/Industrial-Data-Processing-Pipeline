"""Labelled-document format and loaders for Phase 3 evaluation.

Labels are stored as JSON Lines so a dataset can grow without rewriting one
large JSON file. Paths are relative to a dataset root and must stay inside it.
No document text is required; when supplied it is only used for local metrics.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from services.classification import (
    DOCUMENT_TYPES,
    MIN_LABELLED_SAMPLES,
    MIN_UNKNOWN_SAMPLES,
)

LabelType = Literal[
    "receipt",
    "invoice",
    "evaluation_sheet",
    "prescription",
    "form",
    "unknown",
]
SourceType = Literal["synthetic", "anonymized", "other"]
SchemaColumnType = Literal["text", "integer", "decimal", "date", "boolean"]


class LabelError(ValueError):
    """A label file is malformed or references an unsafe path."""


class ExpectedTable(BaseModel):
    model_config = ConfigDict(extra="forbid")

    headers: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)


class ExpectedSchemaColumn(BaseModel):
    """One column the schema suggester should produce for a document.

    ``source`` is either ``field:<field_key>`` or ``table:<header>``. System
    blank columns (source file/page) are implied and must not be listed.
    """

    model_config = ConfigDict(extra="forbid")

    header: str = Field(min_length=1, max_length=100)
    type: SchemaColumnType = "text"
    source: str = Field(min_length=1, max_length=200)

    @field_validator("source")
    @classmethod
    def _source_shape(cls, value: str) -> str:
        """Validate that a schema column source uses 'field:<key>' or 'table:<header>' format."""
        kind, separator, reference = value.partition(":")
        if not separator or kind not in {"field", "table"} or not reference.strip():
            raise ValueError(
                "schema column sources must be 'field:<field_key>' or "
                "'table:<header>'"
            )
        return value


class DocumentLabel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    path: str = Field(min_length=1, max_length=500)
    document_type: LabelType
    verified: bool = False
    source: SourceType = "synthetic"
    notes: str = Field(default="", max_length=500)
    fields: dict[str, str | int | float | bool | None] | None = None
    text: str | None = None
    tables: list[ExpectedTable] | None = None
    schema_columns: list[ExpectedSchemaColumn] | None = None

    @field_validator("path")
    @classmethod
    def _relative_path(cls, value: str) -> str:
        """Ensure a label path is relative and does not traverse outside the dataset root."""
        candidate = Path(value)
        if candidate.is_absolute() or candidate.drive:
            raise ValueError("label paths must be relative to the dataset root")
        if ".." in candidate.parts:
            raise ValueError("label paths cannot leave the dataset root")
        return candidate.as_posix()

    @field_validator("fields")
    @classmethod
    def _field_keys(
        cls,
        value: dict[str, str | int | float | bool | None] | None,
    ) -> dict[str, str | int | float | bool | None] | None:
        """Validate that field label keys contain only lowercase letters, digits, and underscores."""
        if value is None:
            return None
        for key in value:
            if not key or not key.replace("_", "").isalnum() or key.lower() != key:
                raise ValueError(
                    "field keys must be lowercase letters, digits and underscores"
                )
        return value


@dataclass(frozen=True)
class LabelSupport:
    total: dict[str, int]
    verified: dict[str, int]
    required: dict[str, int]

    @property
    def total_count(self) -> int:
        """Return the total number of labelled samples across all document types."""
        return sum(self.total.values())

    @property
    def verified_count(self) -> int:
        """Return the total number of verified samples across all document types."""
        return sum(self.verified.values())

    def unsupported(self) -> list[str]:
        """Return document types whose verified count is below their required threshold."""
        return [
            label
            for label in DOCUMENT_TYPES
            if self.verified.get(label, 0) < self.required.get(label, MIN_LABELLED_SAMPLES)
        ]


def resolve_dataset_path(path: str, dataset_root: Path) -> Path:
    """Resolve a label path and guarantee it stays inside the dataset root."""
    root = Path(dataset_root).resolve()
    candidate = (root / path).resolve()
    try:
        candidate.relative_to(root)
    except ValueError as exc:
        raise LabelError(f"Label path escapes the dataset root: {path}") from exc
    return candidate


def parse_labels(text: str) -> list[DocumentLabel]:
    """Parse and validate JSON Lines text into a list of unique DocumentLabel records."""
    labels: list[DocumentLabel] = []
    seen: set[str] = set()
    for line_number, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        try:
            payload = json.loads(line)
        except ValueError as exc:
            raise LabelError(f"Line {line_number}: invalid JSON: {exc}") from exc
        if not isinstance(payload, dict):
            raise LabelError(f"Line {line_number}: expected a JSON object")
        try:
            label = DocumentLabel.model_validate(payload)
        except ValueError as exc:
            raise LabelError(f"Line {line_number}: {exc}") from exc
        if label.path in seen:
            raise LabelError(f"Line {line_number}: duplicate path {label.path}")
        seen.add(label.path)
        labels.append(label)
    return labels


def load_labels(
    labels_path: Path,
    dataset_root: Path,
    *,
    require_files: bool = True,
) -> list[DocumentLabel]:
    """Read a JSON Lines label file and verify that referenced paths stay inside dataset_root."""
    path = Path(labels_path)
    if not path.is_file():
        raise LabelError(f"Label file not found: {path}")
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise LabelError(f"Could not read {path}: {exc}") from exc

    labels = parse_labels(text)
    for label in labels:
        resolved = resolve_dataset_path(label.path, dataset_root)
        if require_files and not resolved.is_file():
            raise LabelError(f"Labelled file not found: {label.path}")
    return labels


def support_counts(
    labels: list[DocumentLabel],
    *,
    min_samples: int = MIN_LABELLED_SAMPLES,
    min_unknown: int = MIN_UNKNOWN_SAMPLES,
) -> LabelSupport:
    """Count total, verified, and required samples per document type."""
    total = {label: 0 for label in DOCUMENT_TYPES}
    verified = {label: 0 for label in DOCUMENT_TYPES}
    required = {
        label: min_unknown if label == "unknown" else min_samples
        for label in DOCUMENT_TYPES
    }
    for label in labels:
        total[label.document_type] += 1
        if label.verified:
            verified[label.document_type] += 1
    return LabelSupport(total=total, verified=verified, required=required)


def dump_label(label: DocumentLabel) -> str:
    """Serialise one DocumentLabel to a canonical sorted-key JSON string."""
    return json.dumps(label.model_dump(mode="json"), ensure_ascii=False, sort_keys=True)


def write_labels(labels_path: Path, labels: list[DocumentLabel]) -> None:
    """Atomically write labels sorted by path to a JSON Lines file."""
    path = Path(labels_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    ordered = sorted(labels, key=lambda item: item.path)
    payload = "\n".join(dump_label(label) for label in ordered) + ("\n" if ordered else "")
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(payload, encoding="utf-8")
    temporary.replace(path)
