from __future__ import annotations

import io
import secrets
import shutil

from openpyxl import load_workbook

from db import create_job, get_db, get_job, set_setting
from services.results import load_result
from services.runner import process_job
from services.storage import safe_job_dir
from services.suggestion_store import load_suggestion
from tests.helpers import csrf_token, make_text_pdf


def test_processing_writes_a_suggestion_but_no_approval(app, tmp_path):
    pdf = make_text_pdf(tmp_path / "invoice.pdf")
    job_id = secrets.token_hex(16)

    with app.app_context():
        set_setting(get_db(), "auto_approve", "0")
        get_db().commit()
        create_job(job_id, "invoice.pdf", "pdf")
        upload_dir = safe_job_dir(app.config["PATHS"]["uploads"], job_id)
        upload_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pdf, upload_dir / "invoice.pdf")

    process_job(app, job_id)

    with app.app_context():
        job = get_job(job_id)
        assert job is not None
        assert job["status"] == "review", job["error"]
        result = load_result(app.config["DATA_DIR"], job)
        assert result is not None
        assert result.proposed_schema is None

        suggestion = load_suggestion(app.config["DATA_DIR"], job_id)
        assert suggestion is not None
        assert suggestion.source == "rules"
        assert suggestion.requested_source == "rules"
        assert suggestion.fallback_reason is None
        assert suggestion.suggested_schema is not None
        assert suggestion.suggested_schema.sheets

        source_kinds = {
            column.source.kind
            for sheet in suggestion.suggested_schema.sheets
            for column in sheet.columns
        }
        assert "constant" not in source_kinds


def test_offline_suggestion_can_be_approved_and_exported(app, client, tmp_path):
    pdf = make_text_pdf(tmp_path / "invoice.pdf")
    job_id = secrets.token_hex(16)

    with app.app_context():
        set_setting(get_db(), "auto_approve", "0")
        get_db().commit()
        create_job(job_id, "invoice.pdf", "pdf")
        upload_dir = safe_job_dir(app.config["PATHS"]["uploads"], job_id)
        upload_dir.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(pdf, upload_dir / "invoice.pdf")

    process_job(app, job_id)

    with app.app_context():
        job = get_job(job_id)
        assert job is not None and job["status"] == "review"
        suggestion = load_suggestion(app.config["DATA_DIR"], job_id)
        assert suggestion is not None and suggestion.suggested_schema is not None
        schema_payload = suggestion.suggested_schema.model_dump(mode="json")

    token = csrf_token(client)
    approved = client.post(
        f"/api/jobs/{job_id}/schema",
        json={"schema": schema_payload},
        headers={"X-CSRF-Token": token},
    )
    assert approved.status_code == 200
    assert approved.get_json()["schema_status"] == "approved"

    exported = client.get(f"/api/jobs/{job_id}/export.xlsx")
    assert exported.status_code == 200
    workbook = load_workbook(io.BytesIO(exported.data))
    assert "Extracted data" in workbook.sheetnames
