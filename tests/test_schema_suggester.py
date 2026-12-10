from __future__ import annotations

import json

import httpx

from services.schema_suggester import (
    SuggestionInvalid,
    build_schema_summary,
    canonical_schema,
    generate_schema_suggestion,
    parse_suggested_schema,
    validate_suggested_schema,
)
from services.schema_builder import suggest_schema
from services.suggestion_store import load_suggestion, write_suggestion
from schemas import SuggestionRecord
from tests.phase2_fixtures import make_result


def _model_schema(**overrides) -> dict:
    column = {
        "key": "invoice_no",
        "header": "Invoice No",
        "type": "text",
        "source": {"kind": "field", "field_key": "invoice_no"},
    }
    column.update(overrides)
    return {
        "version": "1.0",
        "sheets": [
            {
                "name": "Extracted data",
                "record_mode": "document",
                "columns": [column],
            }
        ],
    }


def _completion(content: str) -> httpx.Response:
    return httpx.Response(
        200,
        json={"choices": [{"message": {"content": content}}]},
    )


def _local_config() -> dict:
    return {
        "SCHEMA_SUGGESTER": "local",
        "LOCAL_LLM_BASE_URL": "http://model.test/v1",
        "LOCAL_LLM_MODEL": "test-model",
        "LOCAL_LLM_TIMEOUT": 5,
        "SCHEMA_SUGGESTION_INCLUDE_TEXT": False,
    }


def test_summary_excludes_raw_text_and_provenance():
    result = make_result()
    result.pages[0].text = "SECRET RAW PAGE TEXT"
    summary = build_schema_summary(result)
    dumped = summary.model_dump_json()

    assert summary.text_excerpt is None
    assert "SECRET RAW PAGE TEXT" not in dumped
    assert "bbox" not in dumped
    assert "invoice_0042.pdf" not in dumped
    assert summary.document_type.label == "unknown"
    assert {field.key for field in summary.fields} == {
        "invoice_no",
        "invoice_date",
        "total",
        "customer_name",
    }
    assert summary.tables[0].headers == ["Item", "Quantity", "Amount"]
    assert len(summary.tables[0].sample_rows) <= 3


def test_summary_text_is_opt_in():
    result = make_result()
    result.pages[0].text = "Visible only when enabled"
    summary = build_schema_summary(result, include_text=True)
    assert summary.text_excerpt == "Visible only when enabled"


def test_rules_suggester_is_offline_and_valid():
    result = make_result(with_schema=False)
    record = generate_schema_suggestion(result, {"SCHEMA_SUGGESTER": "rules"})

    assert record.source == "rules"
    assert record.requested_source == "rules"
    assert record.fallback_reason is None
    assert record.suggested_schema is not None
    assert canonical_schema(record.suggested_schema) == canonical_schema(
        suggest_schema(result)
    )


def test_invalid_json_is_retried_once():
    result = make_result(with_schema=False)
    requests: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        if len(requests) == 1:
            return _completion("this is not json")
        return _completion(json.dumps(_model_schema()))

    record = generate_schema_suggestion(
        result,
        _local_config(),
        transport=httpx.MockTransport(handler),
    )

    assert len(requests) == 2
    assert record.source == "local"
    assert record.attempts == 2
    assert record.model == "test-model"
    assert record.fallback_reason is None
    assert record.suggested_schema is not None
    assert record.suggested_schema.sheets[0].columns[0].source.field_key == "invoice_no"


def test_invalid_output_falls_back_to_rules():
    result = make_result(with_schema=False)

    def handler(request: httpx.Request) -> httpx.Response:
        return _completion("not json")

    record = generate_schema_suggestion(
        result,
        _local_config(),
        transport=httpx.MockTransport(handler),
    )

    assert record.source == "rules"
    assert record.requested_source == "local"
    assert record.attempts == 2
    assert record.fallback_reason
    assert record.suggested_schema is not None


def test_invented_field_is_rejected_and_falls_back():
    result = make_result(with_schema=False)

    def handler(request: httpx.Request) -> httpx.Response:
        return _completion(
            json.dumps(
                _model_schema(
                    key="made_up",
                    header="Made Up",
                    source={"kind": "field", "field_key": "made_up"},
                )
            )
        )

    record = generate_schema_suggestion(
        result,
        _local_config(),
        transport=httpx.MockTransport(handler),
    )

    assert record.source == "rules"
    assert record.fallback_reason
    assert "not found" in record.fallback_reason


def test_constant_sources_are_rejected():
    result = make_result(with_schema=False)

    def handler(request: httpx.Request) -> httpx.Response:
        return _completion(
            json.dumps(
                _model_schema(
                    key="note",
                    header="Note",
                    source={"kind": "constant", "value": "Imported"},
                )
            )
        )

    record = generate_schema_suggestion(
        result,
        _local_config(),
        transport=httpx.MockTransport(handler),
    )

    assert record.source == "rules"
    assert record.fallback_reason
    assert "Constant sources" in record.fallback_reason


def test_hosted_adapter_is_disabled_without_network():
    result = make_result(with_schema=False)

    def handler(request: httpx.Request) -> httpx.Response:  # pragma: no cover
        raise AssertionError("hosted endpoint must not be called")

    record = generate_schema_suggestion(
        result,
        {
            "SCHEMA_SUGGESTER": "hosted",
            "HOSTED_LLM_ENABLED": False,
            "HOSTED_LLM_BASE_URL": "http://hosted.test/v1",
            "HOSTED_LLM_MODEL": "hosted-model",
        },
        transport=httpx.MockTransport(handler),
    )

    assert record.source == "rules"
    assert record.requested_source == "hosted"
    assert record.fallback_reason
    assert "disabled" in record.fallback_reason.lower()
    assert record.suggested_schema is not None


def test_local_selected_without_configuration_falls_back_to_rules():
    result = make_result(with_schema=False)
    record = generate_schema_suggestion(
        result,
        {
            "SCHEMA_SUGGESTER": "local",
            "LOCAL_LLM_BASE_URL": "",
            "LOCAL_LLM_MODEL": "",
        },
    )

    assert record.source == "rules"
    assert record.requested_source == "local"
    assert record.attempts == 0
    assert record.fallback_reason
    assert "not configured" in record.fallback_reason.lower()
    assert record.suggested_schema is not None


def test_duplicate_mapped_sources_are_rejected():
    result = make_result(with_schema=False)
    payload = _model_schema()
    payload["sheets"][0]["columns"].append(
        {
            "key": "invoice_no_again",
            "header": "Invoice Number",
            "type": "text",
            "source": {"kind": "field", "field_key": "invoice_no"},
        }
    )

    try:
        parse_suggested_schema(json.dumps(payload), result)
    except SuggestionInvalid as exc:
        assert "same source" in str(exc)
    else:  # pragma: no cover - the assertion above should catch this
        raise AssertionError("duplicate sources must be rejected")


def test_validate_suggested_schema_accepts_real_sources():
    result = make_result(with_schema=False)
    schema = parse_suggested_schema(json.dumps(_model_schema()), result)
    validate_suggested_schema(schema, result)
    assert schema.sheets[0].columns[0].header == "Invoice No"


def test_suggestion_store_roundtrip(tmp_path):
    result = make_result(with_schema=False)
    record = SuggestionRecord(
        source="rules",
        requested_source="rules",
        created_at="2026-12-09T10:00:00",
        suggested_schema=suggest_schema(result),
    )

    path = write_suggestion(tmp_path, "a" * 32, record)
    assert path is not None and path.is_file()

    loaded = load_suggestion(tmp_path, "a" * 32)
    assert loaded is not None
    assert loaded.source == "rules"
    assert loaded.suggested_schema is not None
    assert loaded.suggested_schema.sheets[0].name == "Extracted data"


def test_suggestion_store_ignores_malformed_sidecar(tmp_path):
    result_dir = tmp_path / "results"
    result_dir.mkdir(parents=True)
    (result_dir / f"{'a' * 32}.suggestion.json").write_text("{not json", encoding="utf-8")
    assert load_suggestion(tmp_path, "a" * 32) is None
