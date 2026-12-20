from __future__ import annotations

from pathlib import Path

from ml.analyzer import DocumentAnalyzer
from services.ml_client import MLAnalysisClientError
from tests.helpers import csrf_token
from tests.ml_fixtures import FakeClassifier, invoice_result
from tests.phase2_fixtures import seed_result


def sample_analysis():
    analyzer = DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", label="invoice", confidence=0.92
        ),
        bert=FakeClassifier("bert", label="invoice", confidence=0.9),
    )
    return analyzer.analyze(invoice_result())


def test_analysis_requires_enabled_flag(client, app):
    result = invoice_result()
    seed_result(app, result)
    app.config["ML_ENABLED"] = False
    response = client.post(
        f"/api/jobs/{result.job_id}/analysis",
        headers={"X-CSRF-Token": csrf_token(client)},
    )
    assert response.status_code == 409
    assert "disabled" in response.get_json()["error"].lower()


def test_analysis_requires_ready_result(client, app):
    app.config["ML_ENABLED"] = True
    app.config["ML_SERVICE_URL"] = "http://ml.local"
    response = client.post(
        f"/api/jobs/{'b' * 32}/analysis",
        headers={"X-CSRF-Token": csrf_token(client)},
    )
    assert response.status_code == 409


def test_analysis_unknown_job_returns_404(client, app):
    app.config["ML_ENABLED"] = True
    token = csrf_token(client)
    response = client.post(
        f"/api/jobs/{'f' * 32}/analysis",
        headers={"X-CSRF-Token": token},
    )
    assert response.status_code == 404
    assert client.get(f"/api/jobs/{'f' * 32}/analysis").status_code == 404


def test_get_analysis_returns_404_before_first_run(client, app):
    result = invoice_result()
    seed_result(app, result)
    response = client.get(f"/api/jobs/{result.job_id}/analysis")
    assert response.status_code == 404


def test_post_analysis_calls_ml_service_and_persists_sidecar(
    client, app, monkeypatch
):
    result = invoice_result()
    seed_result(app, result)
    analysis = sample_analysis()
    calls: list[dict] = []

    def fake_analyze(result_arg, *, service_url, token="", timeout=120):
        calls.append(
            {
                "job_id": result_arg.job_id,
                "service_url": service_url,
                "token": token,
                "timeout": timeout,
            }
        )
        return analysis

    monkeypatch.setattr("routes.api.analyze_result", fake_analyze)
    app.config.update(
        ML_ENABLED=True,
        ML_SERVICE_URL="http://ml.local",
        ML_SERVICE_TOKEN="service-token",
        ML_TIMEOUT=45,
    )

    response = client.post(
        f"/api/jobs/{result.job_id}/analysis",
        headers={"X-CSRF-Token": csrf_token(client)},
    )
    assert response.status_code == 200
    assert response.get_json() == analysis.model_dump(mode="json")
    assert calls == [
        {
            "job_id": result.job_id,
            "service_url": "http://ml.local",
            "token": "service-token",
            "timeout": 45,
        }
    ]

    sidecar = (
        Path(app.config["DATA_DIR"])
        / "results"
        / f"{result.job_id}.analysis.json"
    )
    assert sidecar.is_file()

    fetched = client.get(f"/api/jobs/{result.job_id}/analysis")
    assert fetched.status_code == 200
    assert fetched.get_json() == analysis.model_dump(mode="json")


def test_ml_service_failure_returns_502_and_writes_nothing(
    client, app, monkeypatch
):
    result = invoice_result()
    seed_result(app, result)

    def failing_analyze(*args, **kwargs):
        raise MLAnalysisClientError("The ML service could not be reached.")

    monkeypatch.setattr("routes.api.analyze_result", failing_analyze)
    app.config.update(ML_ENABLED=True, ML_SERVICE_URL="http://ml.local")

    response = client.post(
        f"/api/jobs/{result.job_id}/analysis",
        headers={"X-CSRF-Token": csrf_token(client)},
    )
    assert response.status_code == 502
    assert "could not be reached" in response.get_json()["error"]
    sidecar = (
        Path(app.config["DATA_DIR"])
        / "results"
        / f"{result.job_id}.analysis.json"
    )
    assert not sidecar.exists()
