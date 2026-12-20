"""Optional document-understanding layer.

Importing this package must not import ``torch`` or ``transformers``. The real
model wrappers are imported lazily so the base Flask app and its tests keep
working without the optional ML dependencies.

The package is deliberately independent of Flask. ``ml.analyze`` accepts the
existing ``DocumentResult`` contract and returns a separate ``DocumentAnalysis``
object; it never changes OCR or the persisted result contract.
"""

from .schemas import (
    ClassificationPrediction,
    Correction,
    DocumentAnalysis,
    MissingField,
    PagePrediction,
)

__all__ = [
    "ClassificationPrediction",
    "Correction",
    "DocumentAnalysis",
    "MissingField",
    "PagePrediction",
]
