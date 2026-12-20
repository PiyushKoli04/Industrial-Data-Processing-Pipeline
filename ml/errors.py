"""Errors raised by the optional ML analysis layer."""

from __future__ import annotations


class MLError(Exception):
    """Base class for ML analysis errors."""


class InvalidOcrError(MLError):
    """The OCR input is empty, has no words, or has invalid geometry."""


class ModelNotConfigured(MLError):
    """No fine-tuned checkpoint is configured for this model."""


class ModelLoadError(MLError):
    """A configured checkpoint could not be loaded."""


class ModelInferenceError(MLError):
    """Model inference failed after the model was loaded."""


class LabelMapError(MLError):
    """Checkpoint labels cannot be mapped to the canonical taxonomy."""


class FieldSchemaError(MLError):
    """The document-type field schema file is missing or invalid."""


class VerifiedRecordError(MLError):
    """A verified-record operation was rejected."""
