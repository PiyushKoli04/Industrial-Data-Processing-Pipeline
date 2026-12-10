from __future__ import annotations

from schemas import ColumnSource, ColumnSpec, OutputSchema, SheetSpec
from services.evaluation import schema_suggestion_metrics
from services.labels import DocumentLabel, ExpectedSchemaColumn


def _label(**overrides) -> DocumentLabel:
    payload = {
        "path": "fixtures/example.pdf",
        "document_type": "invoice",
        "verified": True,
        "schema_columns": [
            ExpectedSchemaColumn(
                header="Invoice No", type="text", source="field:invoice_no"
            )
        ],
    }
    payload.update(overrides)
    return DocumentLabel.model_validate(payload)


def _schema(*columns: ColumnSpec) -> OutputSchema:
    return OutputSchema(
        sheets=[
            SheetSpec(
                name="Extracted data",
                record_mode="document",
                columns=[*columns],
            )
        ]
    )


def _blank(key: str, header: str) -> ColumnSpec:
    return ColumnSpec(
        key=key, header=header, type="text", source=ColumnSource(kind="blank")
    )


def _field(key: str, header: str, data_type: str = "text") -> ColumnSpec:
    return ColumnSpec(
        key=key,
        header=header,
        type=data_type,
        source=ColumnSource(kind="field", field_key=key),
    )


def _table(header: str, key: str = "item") -> ColumnSpec:
    return ColumnSpec(
        key=key,
        header=header,
        type="text",
        source=ColumnSource(kind="table_column", table_id="t1", header=header),
    )


def test_exact_suggestion_is_accepted_as_is():
    schema = _schema(
        _blank("source_file", "Source File"),
        _blank("source_page", "Source Page"),
        _field("invoice_no", "Invoice No"),
        _table("Item"),
    )
    label = _label(
        schema_columns=[
            ExpectedSchemaColumn(
                header="Invoice No", type="text", source="field:invoice_no"
            ),
            ExpectedSchemaColumn(header="Item", type="text", source="table:Item"),
        ]
    )

    metrics = schema_suggestion_metrics([label], [schema])

    assert metrics.evaluated == 1
    assert metrics.valid == 1
    assert metrics.accepted == 1
    assert metrics.acceptance == 1.0
    assert metrics.precision == 1.0
    assert metrics.recall == 1.0
    assert metrics.type_accuracy == 1.0
    assert metrics.provisional is False


def test_extra_mapped_column_prevents_as_is_acceptance():
    schema = _schema(
        _blank("source_file", "Source File"),
        _blank("source_page", "Source Page"),
        _field("invoice_no", "Invoice No"),
        _field("total", "Total"),
    )

    metrics = schema_suggestion_metrics([_label()], [schema])

    assert metrics.accepted == 0
    assert metrics.acceptance == 0.0
    assert metrics.precision == 0.5
    assert metrics.recall == 1.0


def test_type_mismatch_is_not_an_exact_match():
    label = _label(
        schema_columns=[
            ExpectedSchemaColumn(header="Total", type="decimal", source="field:total")
        ]
    )
    schema = _schema(_field("total", "Total", "text"))

    metrics = schema_suggestion_metrics([label], [schema])

    assert metrics.matched_columns == 0
    assert metrics.source_header_matches == 1
    assert metrics.type_accuracy == 0.0
    assert metrics.accepted == 0


def test_missing_columns_are_counted_as_recall_loss():
    label = _label(
        schema_columns=[
            ExpectedSchemaColumn(
                header="Invoice No", type="text", source="field:invoice_no"
            ),
            ExpectedSchemaColumn(header="Total", type="decimal", source="field:total"),
        ]
    )
    schema = _schema(_field("invoice_no", "Invoice No"))

    metrics = schema_suggestion_metrics([label], [schema])

    assert metrics.expected_columns == 2
    assert metrics.actual_columns == 1
    assert metrics.recall == 0.5
    assert metrics.accepted == 0


def test_missing_schema_counts_as_invalid_and_fallback_is_reported():
    label = _label()
    metrics = schema_suggestion_metrics([label], [None], fallbacks=[True])

    assert metrics.evaluated == 1
    assert metrics.valid == 0
    assert metrics.validity == 0.0
    assert metrics.accepted == 0
    assert metrics.fallbacks == 1
    assert metrics.precision is None


def test_unlabelled_schema_columns_are_not_evaluated():
    label = _label(schema_columns=None)
    metrics = schema_suggestion_metrics([label], [None])

    assert metrics.evaluated == 0
    assert metrics.acceptance is None
    assert metrics.provisional is False


def test_provisional_labels_mark_acceptance_as_provisional():
    label = _label(verified=False)
    schema = _schema(_field("invoice_no", "Invoice No"))

    metrics = schema_suggestion_metrics([label], [schema])

    assert metrics.accepted == 1
    assert metrics.provisional is True
