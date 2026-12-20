from __future__ import annotations

import httpx
import pytest

from ml.analyzer import DocumentAnalyzer
from ml.schemas import DocumentAnalysis
from services import ml_client
from services.ml_client import MLAnalysisClientError, analyze_result
from tests.ml_fixtures import FakeClassifier, invoice_result


def sample_analysis() -> DocumentAnalysis:
    analyzer = DocumentAnalyzer(
        layoutlmv3=FakeClassifier(
            "layoutlmv3", label="invoice", confidence=0.92
        ),
        bert=FakeClassifier("bert", label="invoice", confidence=0.9),
    )
    return analyzer.analyze(invoice_result())


class FakeResponse:
    def __init__(self, status_code: int = 200, payload=None) -> None:
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeClient:
    def __init__(self, response=None, error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[dict] = []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def post(self, url, json=None, headers=None):
        self.calls.append({"url": url, "json": json, "headers": headers})
        if self.error is not None:
            raise self.error
        return self.response


def install_client(monkeypatch, response=None, error=None) -> FakeClient:
    fake = FakeClient(response=response, error=error)
    monkeypatch.setattr(ml_client.httpx, "Client", lambda timeout: fake)
    return fake


def test_client_posts_result_and_validates_response(monkeypatch):
    analysis = sample_analysis()
    fake = install_client(
        monkeypatch,
        response=FakeResponse(200, analysis.model_dump(mode="json")),
    )
    result = invoice_result()

    returned = analyze_result(
        result,
        service_url="http://ml.local/",
        token="secret",
        timeout=30,
    )

    assert returned == analysis
    call = fake.calls[0]
    assert call["url"] == "http://ml.local/v1/analyze"
    assert call["headers"] == {
        "Accept": "application/json",
        "Authorization": "Bearer secret",
    }
    assert call["json"]["job_id"] == result.job_id
    assert call["json"]["contract_version"] == "1.0"


@pytest.mark.parametrize("status", [401, 413, 422, 500])
def test_client_maps_service_errors(monkeypatch, status):
    payload = {"detail": "The OCR output is empty."} if status == 422 else None
    install_client(monkeypatch, response=FakeResponse(status, payload))
    with pytest.raises(MLAnalysisClientError):
        analyze_result(
            invoice_result(),
            service_url="http://ml.local",
        )


def test_client_reports_timeout(monkeypatch):
    install_client(
        monkeypatch,
        error=httpx.ReadTimeout("timed out"),
    )
    with pytest.raises(MLAnalysisClientError, match="timed out"):
        analyze_result(
            invoice_result(),
            service_url="http://ml.local",
        )


def test_client_rejects_invalid_response_payload(monkeypatch):
    install_client(
        monkeypatch,
        response=FakeResponse(200, {"document_type": "not-a-category"}),
    )
    with pytest.raises(MLAnalysisClientError, match="invalid analysis response"):
        analyze_result(
            invoice_result(),
            service_url="http://ml.local",
        )

    install_client(monkeypatch, response=FakeResponse(200, ValueError("bad json")))
    with pytest.raises(MLAnalysisClientError, match="invalid analysis response"):
        analyze_result(
            invoice_result(),
            service_url="http://ml.local",
        )


def test_client_requires_service_url():
    with pytest.raises(MLAnalysisClientError, match="ML_SERVICE_URL"):
        analyze_result(invoice_result(), service_url="   ")
