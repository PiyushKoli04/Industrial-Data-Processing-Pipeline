from __future__ import annotations

import io
import zipfile

import pytest
from openpyxl import load_workbook

from db import get_db, get_job
from routes.api import _unique_sheet_name
from services.results import load_result
from services.storage import safe_job_dir
from tests.helpers import csrf_token
from tests.phase2_fixtures import make_result, seed_result


def _seed_job(app, job_id: str, file_name: str, sheet_name: str):
    result = make_result(job_id=job_id, file_name=file_name)
    result.proposed_schema.sheets[0].name = sheet_name
    seed_result(app, result)
    with app.app_context():
        db = get_db()
        db.execute(
            "UPDATE jobs SET file_name = ? WHERE id = ?",
            (file_name, job_id),
        )
        db.commit()
    return result


def test_unique_sheet_name_sanitizes_and_deduplicates():
    used: set[str] = set()
    raw = "Bad:Name/With?*[Brackets]\\And-More" + "x" * 20

    first = _unique_sheet_name(raw, used)
    second = _unique_sheet_name(raw, used)
    third = _unique_sheet_name(raw.upper(), used)

    for name in (first, second, third):
        assert len(name) <= 31
        assert not any(char in name for char in r":\/?*[]")
        assert name.strip()
    assert len({first.lower(), second.lower(), third.lower()}) == 3
    assert _unique_sheet_name("", set()) == "Sheet"
    assert _unique_sheet_name("y" * 80, set()) == "y" * 31


def test_merge_batch_export_sanitizes_sheet_names_and_writes_record_cells(client, app):
    token = csrf_token(client)
    file_name = "Long: Invoice/Name? 2026 [Q1]*.pdf"
    sheet_name = "Extracted data"
    _seed_job(app, "a" * 32, file_name, sheet_name)
    _seed_job(app, "b" * 32, file_name, sheet_name)

    response = client.post(
        "/api/jobs/merge-export",
        json={"job_ids": ["a" * 32, "b" * 32]},
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.mimetype == (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    workbook = load_workbook(io.BytesIO(response.data))
    names = workbook.sheetnames
    assert len(names) == 4
    assert len({name.lower() for name in names}) == len(names)
    for name in names:
        assert len(name) <= 31
        assert not any(char in name for char in r":\/?*[]")

    invoice_rows = 0
    for sheet in workbook.worksheets:
        headers = [cell.value for cell in sheet[1]]
        assert headers[:2] == ["Source File", "Source Page"]
        assert sheet.cell(row=2, column=1).value == file_name
        assert sheet.cell(row=2, column=2).value == 1
        if "Invoice No" in headers:
            column = headers.index("Invoice No") + 1
            assert sheet.cell(row=2, column=column).value == "0042"
            invoice_rows += 1
    assert invoice_rows == 2

    exports_dir = app.config["PATHS"]["exports"]
    assert list(exports_dir.glob("batch_merged*")) == []


def test_merge_batch_export_rejects_selection_without_valid_jobs(client):
    token = csrf_token(client)
    response = client.post(
        "/api/jobs/merge-export",
        json={"job_ids": ["f" * 32]},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 400
    assert "valid jobs" in response.get_json()["error"].lower()


def test_export_batch_zip_prefixes_entries_and_cleans_temp_files(client, app):
    token = csrf_token(client)
    file_name = "invoice_1042.pdf"
    _seed_job(app, "a" * 32, file_name, "Extracted data")
    _seed_job(app, "b" * 32, file_name, "Extracted data")

    response = client.post(
        "/api/jobs/export-batch",
        json={"job_ids": ["a" * 32, "b" * 32]},
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 200
    assert response.mimetype == "application/zip"
    with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
        names = set(archive.namelist())
        assert names == {
            "aaaaaaaa_invoice_1042.pdf.xlsx",
            "bbbbbbbb_invoice_1042.pdf.xlsx",
        }
        for name in names:
            workbook = load_workbook(io.BytesIO(archive.read(name)))
            assert "Extracted data" in workbook.sheetnames

    exports_dir = app.config["PATHS"]["exports"]
    assert list(exports_dir.glob("batch_*.xlsx")) == []


def test_delete_batch_removes_flat_result_files_and_tolerates_missing_id(client, app):
    token = csrf_token(client)
    job_id = "a" * 32
    result = make_result(job_id=job_id)
    seed_result(app, result)

    paths = app.config["PATHS"]
    upload_dir = safe_job_dir(paths["uploads"], job_id)
    pages_dir = safe_job_dir(paths["pages"], job_id)
    upload_dir.mkdir(parents=True, exist_ok=True)
    pages_dir.mkdir(parents=True, exist_ok=True)
    (upload_dir / "invoice_0042.pdf").write_bytes(b"%PDF-1.4")
    (pages_dir / "page-001.png").write_bytes(b"png")

    results_dir = paths["results"]
    exports_dir = paths["exports"]
    exports_dir.mkdir(parents=True, exist_ok=True)
    flat_files = [
        results_dir / f"{job_id}.json",
        results_dir / f"{job_id}.meta.json",
        results_dir / f"{job_id}.suggestion.json",
        results_dir / f"{job_id}.imputations.json",
        exports_dir / f"{job_id}.xlsx",
    ]
    for path in flat_files:
        path.write_bytes(b"artifact")
    unrelated = results_dir / "keep-other-job.json"
    unrelated.write_bytes(b"keep")
    similar_prefix = results_dir / f"{job_id}extra.json"
    similar_prefix.write_bytes(b"keep")

    response = client.post(
        "/api/jobs/delete-batch",
        json={"job_ids": [job_id, "f" * 32]},
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 200
    assert response.get_json() == {"deleted": 1, "count": 2}
    with app.app_context():
        assert get_job(job_id) is None
    assert not upload_dir.exists()
    assert not pages_dir.exists()
    assert all(not path.exists() for path in flat_files)
    assert unrelated.exists()
    assert similar_prefix.exists()

    # Deleting only missing ids must not raise an UnboundLocalError.
    response = client.post(
        "/api/jobs/delete-batch",
        json={"job_ids": ["f" * 32]},
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 200
    assert response.get_json() == {"deleted": 0, "count": 1}


@pytest.mark.parametrize(
    "bad_version",
    ["1", 1.0, True, False, None, [1], {"version": 1}],
)
def test_update_records_rejects_non_integer_version(client, app, bad_version):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)
    url = f"/api/jobs/{result.job_id}/records"

    response = client.put(
        url,
        json={
            "version": bad_version,
            "fields": [{"page": 1, "key": "invoice_no", "value": "CHANGED"}],
        },
        headers={"X-CSRF-Token": token},
    )

    assert response.status_code == 400
    assert "version" in response.get_json()["error"].lower()
    with app.app_context():
        job = get_job(result.job_id)
        assert job["version"] == 1
        stored = load_result(app.config["DATA_DIR"], job)
        assert stored is not None
        invoice = next(
            item for item in stored.pages[0].fields if item.key == "invoice_no"
        )
        assert invoice.value == "0042"


def test_update_records_requires_exact_version_and_always_increments(client, app):
    result = make_result()
    seed_result(app, result)
    token = csrf_token(client)
    url = f"/api/jobs/{result.job_id}/records"

    def update(payload: dict):
        return client.put(
            url,
            json=payload,
            headers={"X-CSRF-Token": token},
        )

    conflict = update(
        {
            "version": 2,
            "fields": [{"page": 1, "key": "invoice_no", "value": "JUMP"}],
        }
    )
    assert conflict.status_code == 409
    conflict = update(
        {
            "version": 0,
            "fields": [{"page": 1, "key": "invoice_no", "value": "STALE"}],
        }
    )
    assert conflict.status_code == 409

    with app.app_context():
        job = get_job(result.job_id)
        assert job["version"] == 1
        stored = load_result(app.config["DATA_DIR"], job)
        invoice = next(
            item for item in stored.pages[0].fields if item.key == "invoice_no"
        )
        assert invoice.value == "0042"

    matched = update(
        {
            "version": 1,
            "fields": [{"page": 1, "key": "invoice_no", "value": "EDITED"}],
        }
    )
    assert matched.status_code == 200
    assert matched.get_json()["version"] == 2
    with app.app_context():
        job = get_job(result.job_id)
        assert job["version"] == 2
        stored = load_result(app.config["DATA_DIR"], job)
        invoice = next(
            item for item in stored.pages[0].fields if item.key == "invoice_no"
        )
        assert invoice.value == "EDITED"

    stale = update(
        {
            "version": 1,
            "fields": [{"page": 1, "key": "invoice_no", "value": "OLD"}],
        }
    )
    assert stale.status_code == 409

    omitted = update(
        {"fields": [{"page": 1, "key": "invoice_no", "value": "NO VERSION"}]}
    )
    assert omitted.status_code == 200
    assert omitted.get_json()["version"] == 3
    with app.app_context():
        assert get_job(result.job_id)["version"] == 3

    next_match = update(
        {
            "version": 3,
            "fields": [{"page": 1, "key": "invoice_no", "value": "FOUR"}],
        }
    )
    assert next_match.status_code == 200
    assert next_match.get_json()["version"] == 4
    with app.app_context():
        assert get_job(result.job_id)["version"] == 4
