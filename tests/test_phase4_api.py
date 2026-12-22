from __future__ import annotations

import io

from openpyxl import load_workbook

from services.schema_suggester import generate_schema_suggestion
from services.suggestion_store import write_suggestion
from schemas import ColumnSource, ColumnSpec, OutputSchema, SheetSpec, SuggestionRecord
from tests.helpers import csrf_token
from tests.phase2_fixtures import custom_schema, make_result, seed_result


def _seed_suggestion(app, result):
    record = generate_schema_suggestion(result, {"SCHEMA_SUGGESTER": "rules"})
    written = write_suggestion(app.config["DATA_DIR"], result.job_id, record)
    assert written is not None
    return record


def test_validate_exposes_an_unapproved_suggestion(client, app):
    result = make_result(with_schema=False)
    seed_result(app, result)
    _seed_suggestion(app, result)

    response = client.get(f"/api/jobs/{result.job_id}/validate")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["schema"] is None
    assert payload["schema_status"] == "suggested"
    assert payload["suggestion"]["source"] == "rules"
    assert payload["suggestion"]["requested_source"] == "rules"
    assert payload["suggestion"]["schema"]["sheets"]
    assert payload["summary"]["records"] == 0
    preview = payload["suggested_preview"]
    assert preview["summary"]["records"] == 3
    assert {record["sheet"] for record in preview["records"]} == {
        "Extracted data",
        "Table 1",
    }


def test_approved_schema_clears_the_unapproved_preview(client, app):
    result = make_result(with_schema=False)
    seed_result(app, result)
    suggestion = _seed_suggestion(app, result)
    token = csrf_token(client)

    approved = client.post(
        f"/api/jobs/{result.job_id}/schema",
        json={"schema": suggestion.suggested_schema.model_dump(mode="json")},
        headers={"X-CSRF-Token": token},
    )
    assert approved.status_code == 200
    payload = approved.get_json()
    assert payload["schema_status"] == "approved"
    assert payload["suggested_preview"] is None
    assert payload["summary"]["records"] == 3
    assert len(payload["records"]) == 3


def test_export_is_blocked_until_the_schema_is_approved(client, app):
    result = make_result(with_schema=False)
    seed_result(app, result)
    suggestion = _seed_suggestion(app, result)

    blocked = client.get(f"/api/jobs/{result.job_id}/export.xlsx")
    assert blocked.status_code == 409
    assert "approve" in blocked.get_json()["error"].lower()

    token = csrf_token(client)
    approved = client.post(
        f"/api/jobs/{result.job_id}/schema",
        json={"schema": suggestion.suggested_schema.model_dump(mode="json")},
        headers={"X-CSRF-Token": token},
    )
    assert approved.status_code == 200
    payload = approved.get_json()
    assert payload["schema_status"] == "approved"
    assert payload["suggestion"]["approved_as_suggested"] is True
    assert payload["suggestion"]["approved_at"]

    exported = client.get(f"/api/jobs/{result.job_id}/export.xlsx")
    assert exported.status_code == 200
    workbook = load_workbook(io.BytesIO(exported.data))
    assert workbook.sheetnames[:2] == ["Extracted data", "Table 1"]


def test_approval_with_edits_is_recorded(client, app):
    result = make_result(with_schema=False)
    seed_result(app, result)
    _seed_suggestion(app, result)

    token = csrf_token(client)
    response = client.post(
        f"/api/jobs/{result.job_id}/schema",
        json={"schema": custom_schema().model_dump(mode="json")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["schema_status"] == "approved"
    assert payload["suggestion"]["approved_as_suggested"] is False


def test_approval_without_a_suggestion_still_works(client, app):
    result = make_result(with_schema=False)
    seed_result(app, result)
    token = csrf_token(client)

    response = client.post(
        f"/api/jobs/{result.job_id}/schema",
        json={"schema": custom_schema().model_dump(mode="json")},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["schema_status"] == "approved"
    assert payload["suggestion"] is None


def test_malformed_suggestion_sidecar_is_ignored(client, app, tmp_path):
    result = make_result(with_schema=False)
    seed_result(app, result)
    path = tmp_path / "data" / "results" / f"{result.job_id}.suggestion.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{invalid", encoding="utf-8")

    response = client.get(f"/api/jobs/{result.job_id}/validate")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["schema"] is None
    assert payload["schema_status"] == "none"
    assert payload["suggestion"] is None


def test_saved_suggestion_is_revalidated_before_it_reaches_the_editor(client, app):
    result = make_result(with_schema=False)
    seed_result(app, result)
    invalid_schema = OutputSchema(
        sheets=[
            SheetSpec(
                name="Extracted data",
                record_mode="document",
                columns=[
                    ColumnSpec(
                        key="invented",
                        header="Invented",
                        type="text",
                        source=ColumnSource(kind="field", field_key="invented"),
                    )
                ],
            )
        ]
    )
    record = SuggestionRecord(
        source="rules",
        requested_source="rules",
        created_at="2026-12-09T10:00:00",
        suggested_schema=invalid_schema,
    )
    write_suggestion(app.config["DATA_DIR"], result.job_id, record)

    response = client.get(f"/api/jobs/{result.job_id}/validate")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["schema"] is None
    assert payload["schema_status"] == "none"
    assert payload["suggestion"]["schema"] is None
    assert "no longer matches" in payload["suggestion"]["fallback_reason"]
