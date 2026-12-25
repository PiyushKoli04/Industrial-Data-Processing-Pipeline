from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ColumnType = Literal["text", "integer", "decimal", "date", "boolean"]
SourceKind = Literal["field", "table_column", "constant", "blank"]
RecordMode = Literal["document", "page"]


class ColumnSource(BaseModel):
    """How a sheet column gets its value."""

    model_config = ConfigDict(extra="forbid")

    kind: SourceKind
    field_key: str | None = None
    table_id: str | None = None
    header: str | None = None
    value: str | int | float | bool | None = None

    @model_validator(mode="after")
    def _validate_source(self) -> "ColumnSource":
        """Ensure required locator fields are provided for the chosen source kind."""
        if self.kind == "field" and not self.field_key:
            raise ValueError("field source requires field_key")
        if self.kind == "table_column" and (not self.table_id or not self.header):
            raise ValueError("table_column source requires table_id and header")
        if self.kind == "constant" and self.value is None:
            raise ValueError("constant source requires a value")
        return self


class ColumnSpec(BaseModel):
    """One column in an output sheet."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    header: str = Field(min_length=1, max_length=100)
    type: ColumnType
    source: ColumnSource
    required: bool = False


class SheetSpec(BaseModel):
    """One output sheet and its column mapping."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=31)
    record_mode: RecordMode = "document"
    columns: list[ColumnSpec] = Field(min_length=1)

    @field_validator("name")
    @classmethod
    def _clean_name(cls, value: str) -> str:
        """Trim the sheet name and reject blank or Excel-unsupported characters."""
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("sheet name cannot be blank")
        if any(char in cleaned for char in "[]:*?/\\"):
            raise ValueError("sheet name contains an unsupported character")
        return cleaned

    @model_validator(mode="after")
    def _unique_columns(self) -> "SheetSpec":
        """Ensure column keys and case-insensitive headers are unique in the sheet."""
        keys = [column.key for column in self.columns]
        headers = [column.header.strip().lower() for column in self.columns]
        if len(keys) != len(set(keys)):
            raise ValueError("column keys must be unique")
        if len(headers) != len(set(headers)):
            raise ValueError("column headers must be unique")
        return self


class OutputSchema(BaseModel):
    """Versioned Excel structure produced by a user or a suggester."""

    model_config = ConfigDict(extra="forbid")

    version: Literal["1.0"] = "1.0"
    sheets: list[SheetSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _unique_sheets(self) -> "OutputSchema":
        """Ensure sheet names are unique ignoring case."""
        names = [sheet.name.strip().lower() for sheet in self.sheets]
        if len(names) != len(set(names)):
            raise ValueError("sheet names must be unique")
        return self
