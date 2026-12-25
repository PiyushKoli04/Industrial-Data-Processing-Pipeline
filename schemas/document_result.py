from __future__ import annotations

from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator

from .output_schema import OutputSchema


def _validate_bbox(value: tuple[float, float, float, float]) -> tuple[float, float, float, float]:
    """Validate that a bounding box has non-negative, ordered coordinates."""
    x0, y0, x1, y1 = value
    if x0 < 0 or y0 < 0:
        raise ValueError("bounding box coordinates cannot be negative")
    if x1 < x0 or y1 < y0:
        raise ValueError("bounding box must have x1 >= x0 and y1 >= y0")
    return value


BBox = Annotated[tuple[float, float, float, float], AfterValidator(_validate_bbox)]
FieldType = Literal["text", "integer", "decimal", "date", "boolean"]


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1)
    bbox: BBox


class Word(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    bbox: BBox
    confidence: float = Field(ge=0.0, le=1.0)


class FieldValue(BaseModel):
    """An extracted key/value pair with provenance."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(min_length=1, max_length=64, pattern=r"^[a-z0-9_]+$")
    label: str = Field(min_length=1, max_length=120)
    raw_value: str | None = None
    value: str | int | float | bool | None = None
    data_type: FieldType = "text"
    confidence: float = Field(ge=0.0, le=1.0)
    source: SourceRef | None = None
    flags: list[str] = Field(default_factory=list)


class TableCell(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    bbox: BBox | None = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class TableRow(BaseModel):
    model_config = ConfigDict(extra="forbid")

    cells: list[TableCell] = Field(default_factory=list)


class Table(BaseModel):
    model_config = ConfigDict(extra="forbid")

    table_id: str = Field(min_length=1, max_length=64)
    bbox: BBox | None = None
    headers: list[str] = Field(default_factory=list)
    rows: list[TableRow] = Field(default_factory=list)


class PageResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    page_number: int = Field(ge=1)
    width: float = Field(gt=0)
    height: float = Field(gt=0)
    text: str = ""
    words: list[Word] = Field(default_factory=list)
    fields: list[FieldValue] = Field(default_factory=list)
    tables: list[Table] = Field(default_factory=list)


class DocumentType(BaseModel):
    model_config = ConfigDict(extra="forbid")

    label: str = "unknown"
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class DocumentResult(BaseModel):
    """Contract v1: the shared output of every processing engine."""

    model_config = ConfigDict(extra="forbid")

    contract_version: Literal["1.0"] = "1.0"
    job_id: str = Field(min_length=1, max_length=64)
    file_name: str = Field(min_length=1, max_length=255)
    document_type: DocumentType = Field(default_factory=DocumentType)
    pages: list[PageResult] = Field(default_factory=list)
    proposed_schema: OutputSchema | None = None
    review_required: bool = True

    @field_validator("pages")
    @classmethod
    def _unique_page_numbers(cls, pages: list[PageResult]) -> list[PageResult]:
        """Ensure every page in the result has a distinct page number."""
        numbers = [page.page_number for page in pages]
        if len(numbers) != len(set(numbers)):
            raise ValueError("page numbers must be unique")
        return pages
