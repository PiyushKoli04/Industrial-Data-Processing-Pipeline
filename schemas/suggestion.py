from __future__ import annotations

from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field

from .document_result import DocumentType
from .output_schema import ColumnType, OutputSchema

SuggestionSource = Literal["rules", "local", "hosted"]


class FieldSummary(BaseModel):
    """The compact description of one extracted field sent to a suggester."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64)
    label: str = Field(min_length=1, max_length=120)
    data_type: ColumnType
    occurrences: int = Field(ge=1)
    pages: list[int] = Field(default_factory=list)
    sample_values: list[str] = Field(default_factory=list)


class TableSummary(BaseModel):
    """The compact description of one extracted table sent to a suggester."""

    model_config = ConfigDict(extra="forbid")

    table_id: str = Field(min_length=1, max_length=64)
    headers: list[str] = Field(default_factory=list)
    row_count: int = Field(default=0, ge=0)
    pages: list[int] = Field(default_factory=list)
    sample_rows: list[list[str]] = Field(default_factory=list)


class SchemaSummary(BaseModel):
    """Everything a suggester may see about a document.

    Raw page text is optional and disabled by default. No bounding boxes,
    confidences or file names are included.
    """

    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["1.0"] = "1.0"
    document_type: DocumentType = Field(default_factory=DocumentType)
    page_count: int = Field(default=0, ge=0)
    fields: list[FieldSummary] = Field(default_factory=list)
    tables: list[TableSummary] = Field(default_factory=list)
    text_excerpt: str | None = None


class SuggestionRecord(BaseModel):
    """Persisted sidecar describing one schema suggestion and its approval."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    version: Literal["1.0"] = "1.0"
    source: SuggestionSource
    requested_source: SuggestionSource
    model: str | None = None
    created_at: str = Field(min_length=1)
    attempts: int = Field(default=1, ge=0)
    fallback_reason: str | None = None
    suggested_schema: OutputSchema | None = Field(
        default=None,
        validation_alias=AliasChoices("schema", "suggested_schema"),
        serialization_alias="schema",
    )
    approved_at: str | None = None
    approved_as_suggested: bool | None = None
