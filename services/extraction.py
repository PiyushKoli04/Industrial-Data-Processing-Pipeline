from __future__ import annotations

from dataclasses import dataclass, field
from typing import Sequence

import numpy as np

from schemas import FieldValue, Table, Word
from services.fields import extract_fields
from services.tables import detect_tables


@dataclass
class PageExtraction:
    fields: list[FieldValue] = field(default_factory=list)
    tables: list[Table] = field(default_factory=list)


def extract_page(
    image: np.ndarray | None,
    words: Sequence[Word],
    page_number: int,
    low_confidence_threshold: float = 0.75,
) -> PageExtraction:
    """Run table detection first so table text is not mistaken for field labels."""
    tables = detect_tables(image, words, page_number)
    exclusions = [table.bbox for table in tables if table.bbox is not None]
    fields = extract_fields(
        words,
        page_number,
        low_confidence_threshold=low_confidence_threshold,
        exclude_bboxes=exclusions,
    )
    return PageExtraction(fields=fields, tables=tables)
