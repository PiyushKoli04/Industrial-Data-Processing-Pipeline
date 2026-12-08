from __future__ import annotations

import pytest

from schemas import (
    ColumnSource,
    ColumnSpec,
    OutputSchema,
    SheetSpec,
)
from services.template_matching import rank_templates, score_template
from tests.helpers import csrf_token
from tests.phase2_fixtures import custom_schema, make_result, seed_result


def _template(template_id: str, name: str, schema: OutputSchema) -> dict:
    return {
        "id": template_id,
        "name": name,
        "schema": schema.model_dump(mode="json"),
    }


def _schema(*columns: ColumnSpec) -> OutputSchema:
    return OutputSchema(
        sheets=[
            SheetSpec(
                name="Matched",
                record_mode="document",
                columns=list(columns),
            )
        ]
    )


def _field_column(key: str, header: str, required: bool = False) -> ColumnSpec:
    return ColumnSpec(
        key=key,
        header=header,
        type="text",
        source=ColumnSource(kind="field", field_key=key),
        required=required,
    )


def test_full_template_scores_one_and_ignores_constant_columns():
    result = make_result(with_schema=False)
    match = score_template(
        result,
        _template("tpl-1", "Invoice template", custom_schema()),
    )

    assert match.score == 1.0
    assert match.matched == 4
    assert match.total == 4
    assert match.missing_required == ()


def test_partial_template_scores_the_matched_share():
    result = make_result(with_schema=False)
    schema = _schema(
        _field_column("invoice_no", "Invoice No"),
        _field_column("missing_field", "Missing"),
    )
    match = score_template(result, _template("tpl-2", "Partial", schema))

    assert match.score == 0.5
    assert match.matched == 1
    assert match.total == 2


def test_missing_required_source_blocks_recommendation():
    result = make_result(with_schema=False)
    schema = _schema(_field_column("missing_field", "Missing", required=True))
    match = score_template(result, _template("tpl-3", "Required", schema))

    assert match.score == 0.0
    assert match.missing_required == ("Matched.Missing",)


def test_table_column_source_matches_by_table_id_and_header():
    result = make_result(with_schema=False)
    schema = _schema(
        ColumnSpec(
            key="amount",
            header="Amount",
            type="decimal",
            source=ColumnSource(
                kind="table_column",
                table_id="t1",
                header="Amount",
            ),
        )
    )
    match = score_template(result, _template("tpl-4", "Table", schema))

    assert match.score == 1.0
    assert match.matched == 1


def test_ranking_prefers_complete_templates_then_richer_matches():
    result = make_result(with_schema=False)
    complete = _template("tpl-complete", "Complete", custom_schema())
    partial = _template(
        "tpl-partial",
        "Partial",
        _schema(
            _field_column("invoice_no", "Invoice No"),
            _field_column("missing_field", "Missing"),
        ),
    )
    blocked = _template(
        "tpl-blocked",
        "Blocked",
        _schema(_field_column("missing_field", "Missing", required=True)),
    )

    ranked = rank_templates(result, [partial, blocked, complete])

    assert [item.template_id for item in ranked] == ["tpl-complete", "tpl-partial"]
    assert ranked[0].score == 1.0
    assert ranked[1].score == 0.5


def test_template_match_endpoint_returns_ranked_templates(client, app):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)

    create_response = client.post(
        "/api/templates",
        json={
            "name": "Invoice review template",
            "schema": custom_schema().model_dump(mode="json"),
        },
        headers={"X-CSRF-Token": token},
    )
    assert create_response.status_code == 201

    response = client.get(f"/api/jobs/{result.job_id}/templates/match")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["count"] == 1
    match = payload["matches"][0]
    assert match["name"] == "Invoice review template"
    assert match["score"] == 1.0
    assert match["matched"] == 4


def test_template_match_endpoint_requires_a_job_and_result(client):
    missing_job = client.get("/api/jobs/" + "f" * 32 + "/templates/match")
    assert missing_job.status_code == 404

    missing_result = client.get("/api/jobs/" + "c" * 32 + "/templates/match")
    assert missing_result.status_code == 409
    assert "not available" in missing_result.get_json()["error"]


@pytest.mark.parametrize("limit", [0, 1])
def test_rank_limit_is_respected(limit):
    result = make_result(with_schema=False)
    templates = [
        _template("tpl-a", "A", custom_schema()),
        _template(
            "tpl-b",
            "B",
            _schema(
                _field_column("invoice_no", "Invoice No"),
                _field_column("missing_field", "Missing"),
            ),
        ),
    ]

    assert len(rank_templates(result, templates, limit=limit)) == limit
