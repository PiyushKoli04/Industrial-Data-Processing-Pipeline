"""Model-wrapper tests that never load a real checkpoint or run inference."""

from __future__ import annotations

from pathlib import Path

import pytest

from ml.config import MLSettings
from ml.errors import LabelMapError
from ml.field_schema import load_field_schemas
from ml.models import registry as registry_module
from ml.models.registry import ModelRegistry
from ml.models.transformers_models import (
    BertClassifier,
    LayoutLmv3Classifier,
    _normalise_boxes,
)
from ml.taxonomy import (
    CANONICAL_LABELS,
    load_label_config,
    map_id2label,
    normalize_label,
    rules_label,
)
from tests.ml_fixtures import make_page, word


class FakeTensor:
    def __init__(self, length: int = 4) -> None:
        self.shape = (1, length)

    def to(self, device):
        return self


class FakeProcessor:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def __call__(self, **kwargs):
        self.calls.append(kwargs)
        return {
            "input_ids": FakeTensor(),
            "attention_mask": FakeTensor(),
            "bbox": FakeTensor(),
        }


class FakeTokenizer:
    def __init__(self) -> None:
        self.tokenize_calls: list[str] = []
        self.call: dict | None = None

    def tokenize(self, text: str) -> list[str]:
        self.tokenize_calls.append(text)
        return text.split()

    def __call__(self, text: str, **kwargs):
        self.call = {"text": text, **kwargs}
        return {
            "input_ids": FakeTensor(len(text.split())),
            "attention_mask": FakeTensor(len(text.split())),
        }


class StubLayoutLmv3(LayoutLmv3Classifier):
    def __init__(self, probabilities: list[float] | None = None) -> None:
        super().__init__(
            checkpoint="test-checkpoint",
            base_model="test-base",
            label_config=load_label_config(),
            max_tokens=512,
        )
        self._processor = FakeProcessor()
        self._model = object()
        self._device = "cpu"
        self._labels = {0: "receipt", 1: "invoice"}
        self.forward_inputs: list[dict] = []
        self._probs = probabilities or [0.1, 0.9]

    def _forward(self, inputs):
        self.forward_inputs.append(inputs)
        return {"logits": self._probs}

    def _probabilities(self, outputs):
        return list(self._probs)


class StubBert(BertClassifier):
    def __init__(self, probabilities: list[float] | None = None) -> None:
        super().__init__(
            checkpoint="test-checkpoint",
            base_model="test-base",
            label_config=load_label_config(),
            max_tokens=512,
        )
        self._tokenizer = FakeTokenizer()
        self._model = object()
        self._device = "cpu"
        self._labels = {0: "invoice", 1: "receipt"}
        self.forward_inputs: list[dict] = []
        self._probs = probabilities or [0.8, 0.2]

    def _forward(self, inputs):
        self.forward_inputs.append(inputs)
        return {"logits": self._probs}

    def _probabilities(self, outputs):
        return list(self._probs)


def test_layoutlmv3_uses_ocr_words_and_normalised_boxes():
    classifier = StubLayoutLmv3()
    page = make_page(
        1,
        text="ignored by the layout encoder",
        words=[
            word("Invoice", 200, 100, 400, 200),
            word("Total", 1000, 500, 1500, 600),
        ],
        width=2000,
    )

    prediction = classifier.predict_page(page)

    assert prediction.label == "invoice"
    assert prediction.confidence == pytest.approx(0.9)
    assert prediction.status == "fine_tuned"

    call = classifier._processor.calls[0]
    assert call["text"] == ["Invoice", "Total"]
    assert call["boxes"] == [[100, 100, 200, 200], [500, 500, 750, 600]]
    assert call["truncation"] is True
    assert call["max_length"] == 512
    assert "images" not in call
    # The text-only field on the page is not sent to LayoutLMv3.
    assert call["text"] != [page.text]


def test_normalise_boxes_clamps_to_layoutlm_range():
    page = make_page(
        1,
        words=[
            word("edge", 0, 0, 2000, 2000),
            word("inside", 250, 500, 750, 750),
        ],
    )
    boxes = _normalise_boxes(page)
    assert boxes[0] == [0, 0, 1000, 1000]
    assert boxes[1] == [250, 500, 750, 750]


def test_layoutlmv3_skips_empty_words_and_keeps_boxes_aligned():
    classifier = StubLayoutLmv3()
    page = make_page(
        1,
        words=[
            word("Invoice", 200, 100, 400, 200),
            word("   ", 0, 0, 10, 10),
            word("Total", 600, 100, 800, 200),
        ],
    )
    prediction = classifier.predict_page(page)
    assert prediction.label == "invoice"
    call = classifier._processor.calls[0]
    assert call["text"] == ["Invoice", "Total"]
    assert call["boxes"] == [[200, 100, 400, 200], [600, 100, 800, 200]]


def test_layoutlmv3_detects_truncation_from_token_count():
    classifier = StubLayoutLmv3()

    class LongTokenizer:
        def __call__(self, words, **kwargs):
            assert kwargs["is_split_into_words"] is True
            return {"input_ids": list(range(600))}

    classifier._processor.tokenizer = LongTokenizer()
    page = make_page(1, words=[word("Invoice")])
    _inputs, truncated = classifier._predict(page)
    assert truncated is True


def test_bert_uses_ocr_text_only():
    classifier = StubBert()
    page = make_page(
        1,
        text="TAX INVOICE Total 1240.50",
        words=[word("TAX", 10, 10, 40, 20), word("INVOICE", 45, 10, 100, 20)],
    )

    prediction = classifier.predict_page(page)

    assert prediction.label == "invoice"
    assert prediction.confidence == pytest.approx(0.8)
    assert prediction.status == "fine_tuned"

    tokenizer = classifier._tokenizer
    assert tokenizer.call is not None
    assert tokenizer.call["text"] == "TAX INVOICE Total 1240.50"
    assert "boxes" not in tokenizer.call
    assert "words" not in tokenizer.call
    assert tokenizer.call["max_length"] == 512
    assert tokenizer.call["truncation"] is True


def test_bert_falls_back_to_words_when_page_text_is_empty():
    classifier = StubBert()
    page = make_page(1, text="", words=[word("Invoice"), word("Total")])
    classifier.predict_page(page)
    assert classifier._tokenizer.call["text"] == "Invoice Total"


def test_not_fine_tuned_models_predict_nothing_without_torch():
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
    page = make_page(1, text="TAX INVOICE", words=[word("TAX")])

    for classifier in (layout, bert):
        assert classifier.status == "not_fine_tuned"
        prediction = classifier.predict_page(page)
        assert prediction.label is None
        assert prediction.confidence is None
        assert prediction.status == "not_fine_tuned"


def test_checkpoint_label_map_must_match_canonical_taxonomy():
    config = load_label_config()
    with pytest.raises(LabelMapError):
        map_id2label({0: "LABEL_0", 1: "LABEL_1"}, config)

    mapped = map_id2label(
        {0: "invoice", 1: "bank statement", 2: "unknown"},
        config,
    )
    assert mapped == {0: "invoice", 1: "financial_statement", 2: "other_unknown"}

    assert normalize_label("TAX INVOICE", config) == "invoice"
    assert normalize_label("not a category", config) is None
    assert rules_label("form", config) == "application_form"
    assert rules_label("evaluation_sheet", config) == "other_unknown"
    assert rules_label("financial_statement", config) == "financial_statement"
    assert rules_label("data_table", config) == "other_unknown"
    assert rules_label("unknown", config) == "other_unknown"


def test_registry_creates_models_once_and_reports_status():
    settings = MLSettings(
        layoutlmv3_checkpoint="",
        bert_checkpoint="",
    )
    registry_module.reset_registry()
    try:
        registry = ModelRegistry(settings)
        first_layout, first_bert = registry.classifiers()
        second_layout, second_bert = registry.classifiers()
        assert first_layout is second_layout
        assert first_bert is second_bert
        assert registry.status() == {
            "layoutlmv3": "not_fine_tuned",
            "bert": "not_fine_tuned",
        }
        registry.warmup()  # no checkpoints -> no-op
    finally:
        registry_module.reset_registry()


def test_field_schemas_and_labels_files_cover_taxonomy():
    schema_path = Path(__file__).resolve().parents[1] / "ml" / "field_schemas.json"
    schemas = load_field_schemas(schema_path)
    assert set(schemas) == set(CANONICAL_LABELS)
    for document_type, schema in schemas.items():
        assert schema.document_type == document_type
        keys = [spec.key for spec in schema.fields]
        assert len(keys) == len(set(keys))
