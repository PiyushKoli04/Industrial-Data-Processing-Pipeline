"""FastAPI wrapper around :mod:`ml.analyzer`.

Model loading lives in ``ml.models.registry`` and happens once at startup, not
per request. Authentication is a bearer token when ``ML_SERVICE_TOKEN`` is
set; an unauthenticated local service is allowed but logged as a warning.
"""

from __future__ import annotations

import logging
import secrets
import time
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse

from ml.analyzer import DocumentAnalyzer, build_analyzer
from ml.config import MLSettings, load_ml_settings
from ml.errors import InvalidOcrError, MLError
from ml.schemas import DocumentAnalysis
from schemas import DocumentResult

logger = logging.getLogger(__name__)

SERVICE_VERSION = "0.7.0"


def _configure_logging(level: str) -> None:
    """Configure root logging with the requested log level."""
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    root = logging.getLogger()
    if not root.handlers:
        logging.basicConfig(
            level=numeric,
            format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        )
    else:
        root.setLevel(numeric)


def create_ml_app(
    settings: MLSettings | None = None,
    *,
    analyzer: DocumentAnalyzer | None = None,
) -> FastAPI:
    """Create and configure the FastAPI ML analysis service."""
    settings = settings or load_ml_settings()
    _configure_logging(settings.log_level)
    if (
        not settings.service_token.strip()
        and settings.host.strip().lower() not in {"127.0.0.1", "localhost", "::1"}
    ):
        raise RuntimeError(
            "ML_SERVICE_TOKEN is required when ML_HOST is not loopback."
        )
    injected = analyzer is not None
    if analyzer is None:
        analyzer = build_analyzer(settings)
    max_bytes = int(settings.max_request_mb) * 1024 * 1024

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        """Warm up ML models and log service readiness at startup."""
        if not injected:
            from ml.models.registry import get_registry

            # Loads checkpoints once (a no-op in not_fine_tuned mode). A failed
            # warmup is logged by the registry and does not stop the service.
            get_registry(settings).warmup()
        if not settings.service_token.strip():
            logger.warning(
                "ML_SERVICE_TOKEN is empty; the ML service is unauthenticated. "
                "Use it only on a trusted local interface."
            )
        logger.info(
            "ML service ready (models: layoutlmv3=%s, bert=%s).",
            getattr(analyzer.layoutlmv3, "status", "unavailable"),
            getattr(analyzer.bert, "status", "unavailable"),
        )
        yield

    app = FastAPI(
        title="DocuSheet ML Analysis",
        version=SERVICE_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.analyzer = analyzer

    def require_token(authorization: str | None = Header(default=None)) -> None:
        """Verify the Bearer token when ML_SERVICE_TOKEN is configured."""
        expected = settings.service_token.strip()
        if not expected:
            return
        if not authorization:
            raise HTTPException(
                status_code=401,
                detail="Missing bearer token.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        scheme, _, supplied = authorization.partition(" ")
        if scheme.lower() != "bearer" or not supplied.strip():
            raise HTTPException(
                status_code=401,
                detail="Invalid authorization header.",
                headers={"WWW-Authenticate": "Bearer"},
            )
        if not secrets.compare_digest(
            supplied.strip().encode("utf-8"),
            expected.encode("utf-8"),
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid access token.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.middleware("http")
    async def limit_request_size(request, call_next):
        """Reject POST /v1/analyze requests whose Content-Length exceeds the limit."""
        if request.method == "POST" and request.url.path == "/v1/analyze":
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    declared = int(content_length)
                except ValueError:
                    declared = 0
                if declared > max_bytes:
                    return JSONResponse(
                        status_code=413,
                        content={"detail": "Request is too large."},
                    )
        return await call_next(request)

    @app.get("/")
    def index() -> dict[str, object]:
        """Return basic service info and available endpoints."""
        return {
            "service": "docu-sheet-ml",
            "version": SERVICE_VERSION,
            "status": "ok",
            "endpoints": {
                "health": "/health",
                "analyze": "POST /v1/analyze",
            },
        }

    @app.get("/health")
    def health() -> dict[str, object]:
        """Return service status, device, and loaded model statuses."""
        return {
            "status": "ok",
            "service": "docu-sheet-ml",
            "version": SERVICE_VERSION,
            "device": settings.device,
            "models": {
                "layoutlmv3": getattr(
                    analyzer.layoutlmv3, "status", "unavailable"
                ),
                "bert": getattr(analyzer.bert, "status", "unavailable"),
            },
        }

    @app.post("/v1/analyze", response_model=DocumentAnalysis)
    def analyze_document(
        result: DocumentResult,
        _authorized: None = Depends(require_token),
    ) -> DocumentAnalysis:
        """Run ML analysis on an OCR DocumentResult and return the analysis."""
        started = time.perf_counter()
        try:
            analysis = analyzer.analyze(result)
        except InvalidOcrError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except MLError as exc:
            logger.exception("ML analysis failed for job %s.", result.job_id)
            raise HTTPException(
                status_code=500,
                detail="ML analysis failed.",
            ) from exc
        logger.info(
            "Analyzed job=%s pages=%d in %.1f ms.",
            result.job_id,
            analysis.pages_analyzed,
            (time.perf_counter() - started) * 1000.0,
        )
        return analysis

    return app


def app() -> FastAPI:  # pragma: no cover - uvicorn factory entrypoint
    """Return a configured ML FastAPI app instance for Uvicorn factory mode."""
    return create_ml_app()
