"""Shared interfaces for the optional document classifiers."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from schemas import PageResult


@dataclass(frozen=True)
class ModelPagePrediction:
    """One model's prediction for one page.

    ``label`` is ``None`` when no honest prediction can be made. This is the
    normal result in ``not_fine_tuned`` mode and must never be replaced with a
    guessed label.
    """

    label: str | None
    confidence: float | None
    status: str = "fine_tuned"
    error: str | None = None


class PageClassifier(Protocol):
    """A classifier that predicts one canonical label per page."""

    name: str
    status: str

    def predict_page(self, page: PageResult) -> ModelPagePrediction:
        """Predict the document label and confidence for a single page."""
        ...
