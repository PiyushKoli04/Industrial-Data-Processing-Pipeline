from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from ml.models.base import ModelPagePrediction
from schemas import DocumentResult, FieldValue, PageResult, SourceRef, Word


def word(
    text: str,
    x0: float = 10,
    y0: float = 10,
    x1: float = 90,
    y1: float = 25,
    confidence: float = 0.95,
) -> Word:
    return Word(
        text=text,
        bbox=(x0, y0, x1, y1),
        confidence=confidence,
    )


def field(
    key: str,
    label: str,
    raw_value: str | None,
    value: Any,
    data_type: str = "text",
    confidence: float = 0.95,
    page: int = 1,
) -> FieldValue:
    return FieldValue(
        key=key,
        label=label,
        raw_value=raw_value,
        value=value,
        data_type=data_type,
        confidence=confidence,
        source=SourceRef(page=page, bbox=(40, 40, 240, 60)),
    )


def make_page(
    number: int = 1,
    *,
    text: str = "",
    words: Sequence[Word] = (),
    fields: Sequence[FieldValue] = (),
    width: float = 1000,
    height: float = 1000,
) -> PageResult:
    return PageResult(
        page_number=number,
        width=width,
        height=height,
        text=text,
        words=list(words),
        fields=list(fields),
    )


INVOICE_TEXT = (
    "TAX INVOICE\n"
    "Invoice No: INV-1042\n"
    "Invoice Date: 2026-01-15\n"
    "Total: 1240.50"
)


def invoice_fields(
    *,
    page: int = 1,
    include_total: bool = True,
    invoice_no: str = "INV-1042",
    invoice_date: str = "2026-01-15",
    date_value: Any = "2026-01-15",
    total_confidence: float = 0.95,
) -> list[FieldValue]:
    fields = [
        field("invoice_no", "Invoice No", invoice_no, invoice_no, "text", page=page),
        field(
            "invoice_date",
            "Invoice Date",
            invoice_date,
            date_value,
            "date",
            page=page,
        ),
    ]
    if include_total:
        fields.append(
            field(
                "total",
                "Total",
                "1,240.50",
                1240.5,
                "decimal",
                confidence=total_confidence,
                page=page,
            )
        )
    return fields


def invoice_result(
    *,
    job_id: str = "a" * 32,
    pages: Sequence[PageResult] | None = None,
    text: str = INVOICE_TEXT,
    fields: Sequence[FieldValue] | None = None,
    words: Sequence[Word] | None = None,
) -> DocumentResult:
    if pages is None:
        page_fields = list(fields) if fields is not None else invoice_fields()
        page_words = (
            list(words)
            if words is not None
            else [
                word("TAX", 10, 10, 50, 25),
                word("INVOICE", 55, 10, 120, 25),
                word("INV-1042", 10, 40, 100, 55),
            ]
        )
        pages = [
            make_page(1, text=text, words=page_words, fields=page_fields)
        ]
    return DocumentResult(
        job_id=job_id,
        file_name="invoice_1042.pdf",
        pages=list(pages),
    )


class FakeClassifier:
    """Configurable stand-in for a LayoutLMv3 or BERT wrapper."""

    def __init__(
        self,
        name: str,
        *,
        label: str | None = None,
        confidence: float | None = None,
        status: str = "fine_tuned",
        predictions: Sequence[ModelPagePrediction] | None = None,
        error: Exception | None = None,
    ) -> None:
        self.name = name
        self.status = status
        self.error = error
        self.calls: list[int] = []
        self._predictions = list(predictions) if predictions is not None else None
        self._default = ModelPagePrediction(
            label=label,
            confidence=confidence,
            status=status,
        )

    def predict_page(self, page: PageResult) -> ModelPagePrediction:
        self.calls.append(page.page_number)
        if self.error is not None:
            raise self.error
        if self._predictions is not None:
            index = len(self.calls) - 1
            if index < len(self._predictions):
                return self._predictions[index]
            if self._predictions:
                return self._predictions[-1]
        return self._default
