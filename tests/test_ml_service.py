from __future__ import annotations

from fastapi.testclient import TestClient

from ml.analyzer import DocumentAnalyzer
from ml.config import MLSettings
from ml_service.app import create_ml_app
from schemas import DocumentResult
from tests.ml_fixtures import FakeClassifier, invoice_result, make_page


def make_analyzer() -> DocumentAnalyzer:
    return DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", label="invoice", confidence=0.93
        ),
        bert=FakeClassifier("bert", label="invoice", confidence=0.91),
    )


def test_health_reports_model_status():
    analyzer = make_analyzer()
    settings = MLSettings(service_token="")
    app = create_ml_app(settings, analyzer=analyzer)
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    assert payload["service"] == "docu-sheet-ml"
    assert payload["models"] == {"layoutlmv3": "fine_tuned", "bert": "fine_tuned"}


def test_root_returns_service_information():
    settings = MLSettings(service_token="")
    app = create_ml_app(settings, analyzer=make_analyzer())
    with TestClient(app) as client:
        response = client.get("/")
    assert response.status_code == 200
    payload = response.json()
    assert payload["service"] == "docu-sheet-ml"
    assert payload["status"] == "ok"
    assert payload["endpoints"]["health"] == "/health"
    assert payload["endpoints"]["analyze"] == "POST /v1/analyze"


def test_analyze_returns_structured_response_with_bearer_token():
    settings = MLSettings(service_token="secret-token")
    app = create_ml_app(settings, analyzer=make_analyzer())
    payload = invoice_result().model_dump(mode="json")

    with TestClient(app) as client:
        response = client.post(
            "/v1/analyze",
            json=payload,
            headers={"Authorization": "Bearer secret-token"},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["document_type"] == "invoice"
    assert body["classification"]["classification_source"] == "models"
    assert body["classification"]["agreement"] is True
    assert isinstance(body["missing_fields"], list)
    assert isinstance(body["corrections"], list)
    assert isinstance(body["manual_review_required"], bool)
    assert body["pages_analyzed"] == 1


def test_missing_or_wrong_token_is_rejected():
    settings = MLSettings(service_token="secret-token")
    app = create_ml_app(settings, analyzer=make_analyzer())
    payload = invoice_result().model_dump(mode="json")

    with TestClient(app) as client:
        missing = client.post("/v1/analyze", json=payload)
        wrong = client.post(
            "/v1/analyze",
            json=payload,
            headers={"Authorization": "Bearer wrong-token"},
        )
        health = client.get("/health")

    assert missing.status_code == 401
    assert wrong.status_code == 401
    assert health.status_code == 200


def test_local_service_without_token_is_allowed():
    settings = MLSettings(service_token="")
    app = create_ml_app(settings, analyzer=make_analyzer())
    payload = invoice_result().model_dump(mode="json")
    with TestClient(app) as client:
        response = client.post("/v1/analyze", json=payload)
    assert response.status_code == 200


def test_empty_ocr_returns_422():
    settings = MLSettings(service_token="")
    app = create_ml_app(settings, analyzer=make_analyzer())
    blank = DocumentResult(
        job_id="a" * 32,
        file_name="blank.pdf",
        pages=[make_page(1, text="", words=[], fields=[])],
    )
    with TestClient(app) as client:
        response = client.post("/v1/analyze", json=blank.model_dump(mode="json"))
    assert response.status_code == 422
    assert "OCR" in response.json()["detail"] or "pages" in response.json()["detail"]


def test_invalid_payload_is_rejected_by_schema():
    settings = MLSettings(service_token="")
    app = create_ml_app(settings, analyzer=make_analyzer())
    with TestClient(app) as client:
        response = client.post("/v1/analyze", json={"job_id": "short"})
    assert response.status_code == 422


def test_default_service_without_checkpoints_reports_not_fine_tuned():
    from ml.models.registry import reset_registry

    settings = MLSettings(
        service_token="",
        layoutlmv3_checkpoint="",
        bert_checkpoint="",
    )
    reset_registry()
    try:
        app = create_ml_app(settings)
        with TestClient(app) as client:
            health = client.get("/health")
            assert health.status_code == 200
            assert health.json()["models"] == {
                "layoutlmv3": "not_fine_tuned",
                "bert": "not_fine_tuned",
            }
            response = client.post(
                "/v1/analyze",
                json=invoice_result().model_dump(mode="json"),
            )
        assert response.status_code == 200
        body = response.json()
        assert body["document_type"] == "invoice"
        assert body["classification"]["layoutlmv3_prediction"] is None
        assert body["classification"]["bert_prediction"] is None
        assert body["classification"]["model_status"] == "not_fine_tuned"
        assert body["classification"]["classification_source"] == "rules_fallback"
        assert body["manual_review_required"] is True
    finally:
        reset_registry()
