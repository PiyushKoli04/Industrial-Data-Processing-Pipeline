"""Behavioral tests for the ML analysis layer using mocked model outputs."""

from __future__ import annotations

import pytest

from ml.analyzer import DocumentAnalyzer
from ml.errors import InvalidOcrError
from ml.models.base import ModelPagePrediction
from ml.models.transformers_models import BertClassifier, LayoutLmv3Classifier
from ml.taxonomy import load_label_config
from schemas import DocumentResult
from services.verified_records import DbVerifiedRecordProvider, create_verified_record
from tests.ml_fixtures import (
    INVOICE_TEXT,
    FakeClassifier,
    field,
    invoice_fields,
    invoice_result,
    make_page,
    word,
)


def analyzer_with(layout_label, layout_conf, bert_label, bert_conf, **kwargs):
    return DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", label=layout_label, confidence=layout_conf
        ),
        bert=FakeClassifier("bert", label=bert_label, confidence=bert_conf),
        **kwargs,
    )


def test_models_agree_and_clean_invoice_needs_no_review():
    analyzer = analyzer_with("invoice", 0.92, "invoice", 0.88)
    analysis = analyzer.analyze(invoice_result())

    assert analysis.document_type == "invoice"
    assert analysis.classification.layoutlmv3_prediction == "invoice"
    assert analysis.classification.bert_prediction == "invoice"
    assert analysis.classification.agreement is True
    assert analysis.classification.classification_source == "models"
    assert analysis.classification.confidence == pytest.approx(0.88)
    assert analysis.classification.model_status == "fine_tuned"
    assert analysis.classification.layoutlmv3_status == "fine_tuned"
    assert analysis.classification.bert_status == "fine_tuned"
    assert analysis.classification.inference_ms is not None
    assert analysis.pages_analyzed == 1

    # Optional fields are reported as optional, not as problems.
    assert all(
        item.status == "optional"
        for item in analysis.missing_fields
        if not item.required
    )
    assert all(
        item.field not in {"invoice_number", "invoice_date", "total"}
        for item in analysis.missing_fields
    )
    assert analysis.corrections == []
    assert analysis.manual_review_required is False


def test_models_disagree_is_flagged_and_rules_fallback_is_used():
    analyzer = analyzer_with("receipt", 0.91, "invoice", 0.84)
    analysis = analyzer.analyze(invoice_result())

    classification = analysis.classification
    assert classification.agreement is False
    assert classification.layoutlmv3_prediction == "receipt"
    assert classification.bert_prediction == "invoice"
    assert classification.classification_source == "rules_fallback"
    assert analysis.document_type == "invoice"
    assert classification.review_reason is not None
    assert "disagree" in classification.review_reason.lower()
    assert analysis.manual_review_required is True
    assert len(classification.per_page) == 1
    assert classification.per_page[0].layoutlmv3_prediction == "receipt"
    assert classification.per_page[0].bert_prediction == "invoice"


def test_low_confidence_agreement_requires_manual_review():
    analyzer = analyzer_with("invoice", 0.45, "invoice", 0.50)
    analysis = analyzer.analyze(invoice_result())

    classification = analysis.classification
    assert classification.agreement is True
    assert classification.classification_source == "models"
    assert classification.confidence == pytest.approx(0.45)
    assert classification.review_reason is not None
    assert "confidence" in classification.review_reason.lower()
    assert analysis.manual_review_required is True


def test_not_fine_tuned_models_return_no_predictions_and_use_rules():
    label_config = load_label_config()
    layout = LayoutLmv3Classifier(
        checkpoint="",
        base_model="microsoft/layoutlmv3-base",
        label_config=label_config,
    )
    bert = BertClassifier(
        checkpoint="",
        base_model="bert-base-uncased",
        label_config=label_config,
    )
    analyzer = DocumentAnalyzer(layoutlmv3=layout, bert=bert)
    analysis = analyzer.analyze(invoice_result())

    classification = analysis.classification
    assert classification.layoutlmv3_prediction is None
    assert classification.bert_prediction is None
    assert classification.layoutlmv3_confidence is None
    assert classification.bert_confidence is None
    assert classification.agreement is False
    assert classification.model_status == "not_fine_tuned"
    assert classification.classification_source == "rules_fallback"
    assert analysis.document_type == "invoice"
    assert classification.confidence > 0
    assert analysis.manual_review_required is True
    assert "fallback" in (classification.review_reason or "").lower()


def test_unavailable_models_do_not_produce_fake_labels():
    analyzer = DocumentAnalyzer(layoutlmv3=None, bert=None)
    analysis = analyzer.analyze(invoice_result())

    assert analysis.classification.model_status == "unavailable"
    assert analysis.classification.layoutlmv3_prediction is None
    assert analysis.classification.bert_prediction is None
    assert analysis.classification.classification_source == "rules_fallback"
    assert analysis.manual_review_required is True


def test_single_model_prediction_still_requires_manual_review():
    analyzer = DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", label="invoice", confidence=0.9
        ),
        bert=FakeClassifier(
            "bert", label=None, confidence=None, status="not_fine_tuned"
        ),
    )
    analysis = analyzer.analyze(invoice_result())

    classification = analysis.classification
    assert classification.layoutlmv3_prediction == "invoice"
    assert classification.bert_prediction is None
    assert classification.agreement is False
    assert classification.classification_source == "models"
    assert classification.bert_status == "not_fine_tuned"
    assert "only one model" in (classification.review_reason or "").lower()
    assert analysis.manual_review_required is True


def test_model_failure_is_reported_without_crashing_analysis():
    analyzer = DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", error=RuntimeError("boom")
        ),
        bert=FakeClassifier("bert", label="invoice", confidence=0.9),
    )
    analysis = analyzer.analyze(invoice_result())

    classification = analysis.classification
    assert classification.layoutlmv3_prediction is None
    assert classification.layoutlmv3_status == "error"
    assert classification.bert_prediction == "invoice"
    assert classification.classification_source == "models"
    assert analysis.manual_review_required is True


def test_multi_page_predictions_are_aggregated():
    layout = FakeClassifier(
        "layoutlmv3",
        predictions=[
            ModelPagePrediction("invoice", 0.9, "fine_tuned"),
            ModelPagePrediction("invoice", 0.8, "fine_tuned"),
        ],
    )
    bert = FakeClassifier(
        "bert",
        predictions=[
            ModelPagePrediction("receipt", 0.6, "fine_tuned"),
            ModelPagePrediction("invoice", 0.9, "fine_tuned"),
        ],
    )
    analyzer = DocumentAnalyzer(layoutlmv3=layout, bert=bert)
    result = invoice_result(
        pages=[
            make_page(
                1,
                text=INVOICE_TEXT,
                fields=invoice_fields(page=1),
            ),
            make_page(
                2,
                text="Invoice No: INV-1042",
                fields=[
                    field(
                        "invoice_no",
                        "Invoice No",
                        "INV-1042",
                        "INV-1042",
                        "text",
                        page=2,
                    )
                ],
            ),
        ]
    )
    analysis = analyzer.analyze(result)

    assert analysis.pages_analyzed == 2
    assert len(analysis.classification.per_page) == 2
    assert analysis.classification.layoutlmv3_prediction == "invoice"
    assert analysis.classification.layoutlmv3_confidence == pytest.approx(0.85)
    assert analysis.classification.bert_prediction == "invoice"
    assert analysis.classification.bert_confidence == pytest.approx(0.9)
    assert analysis.classification.agreement is True


def test_missing_required_field_is_detected_and_optional_is_distinguished():
    analyzer = analyzer_with("invoice", 0.92, "invoice", 0.88)
    result = invoice_result(fields=invoice_fields(include_total=False))
    analysis = analyzer.analyze(result)

    by_field = {item.field: item for item in analysis.missing_fields}
    assert by_field["total"].status == "missing"
    assert by_field["total"].required is True
    assert by_field["total"].current_value is None
    assert by_field["due_date"].status == "optional"
    assert by_field["due_date"].required is False
    assert analysis.manual_review_required is True


def test_invalid_low_confidence_and_conflicting_fields_are_distinguished():
    analyzer = analyzer_with("invoice", 0.92, "invoice", 0.88)
    pages = [
        make_page(
            1,
            text=INVOICE_TEXT,
            fields=[
                field(
                    "invoice_no", "Invoice No", "INV-1", "INV-1", "text", 0.9, page=1
                ),
                field(
                    "invoice_date",
                    "Invoice Date",
                    "not-a-date",
                    None,
                    "date",
                    0.9,
                    page=1,
                ),
                field(
                    "total", "Total", "1,240.50", 1240.5, "decimal", 0.95, page=1
                ),
                field(
                    "vendor_name", "Vendor", "Acme", "Acme", "text", 0.4, page=1
                ),
            ],
        ),
        make_page(
            2,
            text="Invoice No: INV-2",
            fields=[
                field(
                    "invoice_no", "Invoice No", "INV-2", "INV-2", "text", 0.8, page=2
                )
            ],
        ),
    ]
    analysis = analyzer.analyze(invoice_result(pages=pages))

    by_field = {item.field: item for item in analysis.missing_fields}
    assert by_field["invoice_number"].status == "incorrectly_extracted"
    assert by_field["invoice_number"].current_value == "INV-1"
    assert by_field["invoice_number"].page == 1
    assert by_field["invoice_date"].status == "invalid_format"
    assert by_field["invoice_date"].current_value == "not-a-date"
    assert by_field["vendor_name"].status == "low_confidence"
    assert by_field["vendor_name"].required is False
    assert by_field["vendor_name"].confidence == pytest.approx(0.4)
    assert by_field["due_date"].status == "optional"
    assert "total" not in by_field
    assert analysis.manual_review_required is True


def test_correction_is_found_in_document_context_on_another_page():
    analyzer = analyzer_with("invoice", 0.92, "invoice", 0.88)
    result = invoice_result(
        pages=[
            make_page(
                1,
                text=INVOICE_TEXT,
                fields=invoice_fields(page=1, include_total=False),
                words=[word("TAX", 10, 10, 50, 25), word("INVOICE", 55, 10, 120, 25)],
            ),
            make_page(
                2,
                text="Total: 1,240.50",
                words=[
                    word("Total:", 10, 100, 70, 120, 0.96),
                    word("1,240.50", 80, 100, 160, 120, 0.97),
                ],
            ),
        ]
    )
    analysis = analyzer.analyze(result)

    missing = {item.field: item for item in analysis.missing_fields}
    assert missing["total"].status == "missing"
    assert len(analysis.corrections) == 1
    correction = analysis.corrections[0]
    assert correction.field == "total"
    assert correction.original_value is None
    assert correction.suggested_value == pytest.approx(1240.5)
    assert correction.reason
    assert "page 2" in correction.reason
    assert correction.source == "page:2"
    assert correction.source_text == "1,240.50"
    assert correction.approval_status == "pending"
    assert correction.page == 2
    assert correction.confidence == pytest.approx(min(0.96, 0.97) * 0.9)
    # Suggestions never mutate the OCR/extraction result.
    assert all(
        item.key != "total"
        for page in result.pages
        for item in page.fields
    )


def test_correction_from_verified_record_is_only_a_suggestion(app):
    data_dir = app.config["DATA_DIR"]
    record = create_verified_record(
        data_dir,
        document_type="invoice",
        field_key="total",
        value="250.00",
        verified_by="tester",
    )
    provider = DbVerifiedRecordProvider(data_dir)
    analyzer = DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", label="invoice", confidence=0.92
        ),
        bert=FakeClassifier("bert", label="invoice", confidence=0.88),
        verified_provider=provider,
    )
    result = invoice_result(
        text="TAX INVOICE\nInvoice No: INV-1042\nInvoice Date: 2026-01-15",
        fields=invoice_fields(include_total=False),
        words=[word("TAX", 10, 10, 50, 25), word("INVOICE", 55, 10, 120, 25)],
    )
    analysis = analyzer.analyze(result)

    assert len(analysis.corrections) == 1
    correction = analysis.corrections[0]
    assert correction.field == "total"
    assert correction.original_value is None
    assert correction.suggested_value == pytest.approx(250.0)
    assert correction.source == f"verified_record:{record.id}"
    assert "verified records" in correction.reason
    assert correction.confidence == pytest.approx(0.99)
    assert correction.approval_status == "pending"
    assert correction.page is None
    assert analysis.manual_review_required is True


def test_invalid_verified_record_is_ignored_and_no_fact_is_invented(app):
    data_dir = app.config["DATA_DIR"]
    create_verified_record(
        data_dir,
        document_type="invoice",
        field_key="total",
        value="not-a-number",
    )
    provider = DbVerifiedRecordProvider(data_dir)
    analyzer = DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", label="invoice", confidence=0.92
        ),
        bert=FakeClassifier("bert", label="invoice", confidence=0.88),
        verified_provider=provider,
    )
    result = invoice_result(
        text="TAX INVOICE\nInvoice No: INV-1042\nInvoice Date: 2026-01-15",
        fields=invoice_fields(include_total=False),
        words=[word("TAX", 10, 10, 50, 25), word("INVOICE", 55, 10, 120, 25)],
    )
    analysis = analyzer.analyze(result)

    assert {item.field: item.status for item in analysis.missing_fields}[
        "total"
    ] == "missing"
    assert analysis.corrections == []


def test_empty_ocr_output_is_rejected():
    analyzer = analyzer_with("invoice", 0.9, "invoice", 0.9)
    blank = DocumentResult(
        job_id="a" * 32,
        file_name="blank.pdf",
        pages=[make_page(1, text="", words=[], fields=[])],
    )
    with pytest.raises(InvalidOcrError):
        analyzer.analyze(blank)

    no_pages = DocumentResult(
        job_id="a" * 32,
        file_name="empty.pdf",
        pages=[],
    )
    with pytest.raises(InvalidOcrError):
        analyzer.analyze(no_pages)


def test_response_always_includes_required_top_level_fields():
    analyzer = analyzer_with("certificate", 0.91, "certificate", 0.93)
    analysis = analyzer.analyze(
        invoice_result(
            text="CERTIFICATE OF COMPLETION",
            fields=[],
            words=[word("CERTIFICATE", 10, 10, 100, 25)],
        )
    )
    payload = analysis.model_dump(mode="json")
    for key in (
        "document_type",
        "classification",
        "missing_fields",
        "corrections",
        "manual_review_required",
    ):
        assert key in payload
    assert payload["document_type"] == "certificate"
    assert analysis.manual_review_required is True
