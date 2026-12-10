from __future__ import annotations

import json

import pytest

from services.labels import (
    DocumentLabel,
    LabelError,
    load_labels,
    parse_labels,
    resolve_dataset_path,
    support_counts,
    write_labels,
)


def test_parse_labels_accepts_json_lines():
    labels = parse_labels(
        '\n'.join(
            [
                json.dumps({"path": "a.png", "document_type": "receipt"}),
                '{"path": "b.png", "document_type": "invoice", "verified": true}',
            ]
        )
    )
    assert [label.path for label in labels] == ["a.png", "b.png"]
    assert labels[0].verified is False
    assert labels[1].verified is True


def test_parse_labels_rejects_duplicate_paths():
    text = "\n".join(
        [
            '{"path": "a.png", "document_type": "receipt"}',
            '{"path": "a.png", "document_type": "invoice"}',
        ]
    )
    with pytest.raises(LabelError, match="duplicate"):
        parse_labels(text)


def test_parse_labels_rejects_invalid_type_and_extra_keys():
    with pytest.raises(LabelError):
        parse_labels('{"path": "a.png", "document_type": "passport"}')
    with pytest.raises(LabelError):
        parse_labels(
            '{"path": "a.png", "document_type": "receipt", "unexpected": true}'
        )


def test_expected_schema_columns_require_mapped_sources():
    payload = {
        "path": "a.png",
        "document_type": "invoice",
        "schema_columns": [
            {"header": "Note", "type": "text", "source": "constant:Imported"}
        ],
    }
    with pytest.raises(LabelError):
        parse_labels(json.dumps(payload))


def test_schema_columns_roundtrip_through_write_labels(tmp_path):
    labels = parse_labels(
        '{"path": "a.png", "document_type": "invoice", "schema_columns": '
        '[{"header": "Total", "type": "decimal", "source": "field:total"}]}'
    )
    path = tmp_path / "labels.jsonl"
    write_labels(path, labels)

    loaded = parse_labels(path.read_text(encoding="utf-8"))
    assert loaded[0].schema_columns is not None
    assert loaded[0].schema_columns[0].source == "field:total"
    assert loaded[0].schema_columns[0].type == "decimal"


def test_label_paths_cannot_be_absolute_or_escape_root():
    with pytest.raises(ValueError):
        DocumentLabel(path="C:\\secret.pdf", document_type="receipt")
    with pytest.raises(ValueError):
        DocumentLabel(path="../secret.pdf", document_type="receipt")


def test_resolve_dataset_path_rejects_escape(tmp_path):
    with pytest.raises(LabelError):
        resolve_dataset_path("../outside.pdf", tmp_path)


def test_load_labels_requires_files(tmp_path):
    labels_path = tmp_path / "labels.jsonl"
    labels_path.write_text(
        '{"path": "missing.png", "document_type": "receipt"}\n',
        encoding="utf-8",
    )
    with pytest.raises(LabelError, match="not found"):
        load_labels(labels_path, tmp_path)
    loaded = load_labels(labels_path, tmp_path, require_files=False)
    assert loaded[0].path == "missing.png"


def test_write_and_load_round_trip(tmp_path):
    entries = [
        DocumentLabel(path="b.png", document_type="invoice", verified=True),
        DocumentLabel(path="a.png", document_type="receipt"),
    ]
    labels_path = tmp_path / "labels.jsonl"
    write_labels(labels_path, entries)
    loaded = load_labels(labels_path, tmp_path, require_files=False)
    assert [label.path for label in loaded] == ["a.png", "b.png"]
    assert loaded[1].verified is True


def test_support_counts_and_gate():
    labels = [
        DocumentLabel(path="a.png", document_type="receipt", verified=True),
        DocumentLabel(path="b.png", document_type="receipt"),
        DocumentLabel(path="c.png", document_type="unknown", verified=True),
    ]
    support = support_counts(labels, min_samples=1, min_unknown=1)
    assert support.total["receipt"] == 2
    assert support.verified["receipt"] == 1
    assert support.required["receipt"] == 1
    assert "receipt" not in support.unsupported()
    assert "unknown" not in support.unsupported()
    assert "invoice" in support.unsupported()

    default_support = support_counts(labels)
    assert default_support.required["receipt"] == 30
    assert default_support.required["unknown"] == 20
    assert "receipt" in default_support.unsupported()
