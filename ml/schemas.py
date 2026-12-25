"""Pydantic contracts for the ML analysis response.

These models are separate from ``DocumentResult`` on purpose: adding ML fields
to the versioned result contract would be a breaking change. The analysis is a
sidecar object returned by ``POST /v1/analyze`` and persisted next to the
result JSON.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

FieldStatus = Literal[
    "missing",
    "incorrectly_extracted",
    "invalid_format",
    "low_confidence",
    "optional",
]
ModelStatus = Literal["fine_tuned", "not_fine_tuned", "unavailable", "error"]
ApprovalStatus = Literal["pending", "approved", "rejected"]
ClassificationSource = Literal["models", "rules_fallback", "none"]

ScalarValue = str | int | float | bool | None


def _validate_label(value: str | None) -> str | None:
    """Validate that a non-None label belongs to the canonical taxonomy."""
    if value is None:
        return None
    from .taxonomy import CANONICAL_LABELS

    if value not in CANONICAL_LABELS:
        raise ValueError(f"'{value}' is not a canonical document label")
    return value


class PagePrediction(BaseModel):
    """Per-page predictions from both models, for diagnostics."""

    model_config = ConfigDict(extra="forbid")

    page: int = Field(ge=1)
    layoutlmv3_prediction: str | None = None
    layoutlmv3_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    bert_prediction: str | None = None
    bert_confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @field_validator("layoutlmv3_prediction", "bert_prediction")
    @classmethod
    def _page_label(cls, value: str | None) -> str | None:
        """Ensure per-page model predictions use canonical labels."""
        return _validate_label(value)


class ClassificationPrediction(BaseModel):
    """The requested classification block plus diagnostic fields."""

    model_config = ConfigDict(extra="forbid")

    layoutlmv3_prediction: str | None = None
    bert_prediction: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    agreement: bool
    layoutlmv3_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    bert_confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    model_status: ModelStatus = "not_fine_tuned"
    layoutlmv3_status: ModelStatus | None = None
    bert_status: ModelStatus | None = None
    classification_source: ClassificationSource = "none"
    review_reason: str | None = None
    per_page: list[PagePrediction] = Field(default_factory=list)
    inference_ms: float | None = Field(default=None, ge=0.0)

    @field_validator("layoutlmv3_prediction", "bert_prediction")
    @classmethod
    def _classification_label(cls, value: str | None) -> str | None:
        """Ensure document-level model predictions use canonical labels."""
        return _validate_label(value)


class MissingField(BaseModel):
    """One field that is not cleanly present in the extracted document."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=64)
    status: FieldStatus
    required: bool
    current_value: ScalarValue = None
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    page: int | None = Field(default=None, ge=1)
    message: str | None = None


class Correction(BaseModel):
    """A suggestion only. Nothing here is applied automatically."""

    model_config = ConfigDict(extra="forbid")

    field: str = Field(min_length=1, max_length=64)
    original_value: ScalarValue = None
    suggested_value: ScalarValue = None
    reason: str = Field(min_length=1, max_length=500)
    source: str = Field(min_length=1, max_length=200)
    source_text: str | None = Field(default=None, max_length=500)
    confidence: float = Field(ge=0.0, le=1.0)
    approval_status: ApprovalStatus = "pending"
    page: int | None = Field(default=None, ge=1)


class DocumentAnalysis(BaseModel):
    """Structured response for one document."""

    model_config = ConfigDict(extra="forbid")

    analysis_version: Literal["1.0"] = "1.0"
    document_type: str
    classification: ClassificationPrediction
    missing_fields: list[MissingField] = Field(default_factory=list)
    corrections: list[Correction] = Field(default_factory=list)
    manual_review_required: bool = True
    pages_analyzed: int = Field(default=0, ge=0)

    @field_validator("document_type")
    @classmethod
    def _document_label(cls, value: str) -> str:
        """Ensure document_type is present and uses a canonical label."""
        validated = _validate_label(value)
        if validated is None:
            raise ValueError("document_type is required")
        return validated
