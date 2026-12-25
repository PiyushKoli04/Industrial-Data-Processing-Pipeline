"""FastAPI remote processing service.

Contract: ``POST /v1/process`` returns a DocumentResult JSON object with
``contract_version == "1.0"``. Authentication uses a bearer token. The service
never logs file names or document text, and never persists result JSON.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from contextlib import asynccontextmanager, suppress
from typing import Annotated, Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import JSONResponse

from adapters import (
    AdapterConfigurationError,
    AdapterError,
    AdapterSizeError,
    AdapterValidationError,
    OfflineAdapter,
)
from adapters.offline_adapter import resolve_job_id
from remote_service.settings import RemoteSettings
from remote_service.storage import RemoteStore
from services.storage import (
    InvalidUploadError,
    safe_join,
    validate_upload_metadata,
)

logger = logging.getLogger(__name__)

SERVICE_VERSION = "0.6.0"
CHUNK_SIZE = 1024 * 1024
MULTIPART_SLACK_BYTES = 1024 * 1024


def create_remote_app(settings: RemoteSettings | None = None) -> FastAPI:
    """Create and configure the authenticated FastAPI remote processing app."""
    settings = settings or RemoteSettings()
    if not settings.service_token.strip():
        raise RuntimeError(
            "REMOTE_SERVICE_TOKEN is required. The remote service refuses to "
            "start without bearer-token authentication."
        )

    max_bytes = int(settings.max_upload_mb) * 1024 * 1024
    store = RemoteStore(settings.storage_dir, settings.retention_hours)
    adapter = OfflineAdapter(settings.adapter_config())

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        """Clean up expired uploads on startup and run a background sweeper."""
        store.cleanup_expired()
        if settings.retention_hours <= 0:
            interval = 60.0
        else:
            interval = max(5.0, min(settings.retention_hours * 900.0, 300.0))

        async def sweep() -> None:
            """Periodically delete expired upload directories."""
            while True:
                await asyncio.sleep(interval)
                store.cleanup_expired()

        task = asyncio.create_task(sweep())
        app.state.sweeper = task
        try:
            yield
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    app = FastAPI(
        title="DocuSheet Remote Processing",
        version=SERVICE_VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.adapter = adapter

    def require_token(authorization: str | None = Header(default=None)) -> None:
        """Verify the Bearer authorization header against the configured token."""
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
            settings.service_token.strip().encode("utf-8"),
        ):
            raise HTTPException(
                status_code=401,
                detail="Invalid access token.",
                headers={"WWW-Authenticate": "Bearer"},
            )

    @app.middleware("http")
    async def response_headers(request, call_next):
        """Reject oversized uploads early and attach privacy security headers."""
        if request.url.path == "/v1/process":
            content_length = request.headers.get("content-length")
            if content_length:
                try:
                    declared = int(content_length)
                except ValueError:
                    declared = 0
                if declared > max_bytes + MULTIPART_SLACK_BYTES:
                    return JSONResponse(
                        status_code=413,
                        content={
                            "detail": (
                                f"The upload exceeds the {settings.max_upload_mb} MB limit."
                            )
                        },
                        headers={"Cache-Control": "no-store"},
                    )
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.get("/health")
    def liveness() -> dict[str, str]:
        """Return an unauthenticated liveness status."""
        return {"status": "ok"}

    @app.get("/v1/health", dependencies=[Depends(require_token)])
    def health() -> dict[str, Any]:
        """Return authenticated service metadata, limits, and retention settings."""
        return {
            "status": "ok",
            "version": SERVICE_VERSION,
            "contract_version": "1.0",
            "max_upload_mb": settings.max_upload_mb,
            "retention_hours": settings.retention_hours,
        }

    @app.post("/v1/process", dependencies=[Depends(require_token)])
    def process_document(
        file: Annotated[UploadFile, File()],
        job_id: Annotated[str | None, Form()] = None,
    ) -> JSONResponse:
        """Process an uploaded document and return its contract-valid JSON result."""
        store.cleanup_expired()
        try:
            resolved_job_id = resolve_job_id(job_id)
        except AdapterValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

        try:
            payload = _read_limited(file, max_bytes)
        except AdapterSizeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except AdapterValidationError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        try:
            safe_name, _extension = validate_upload_metadata(
                file.filename or "",
                len(payload),
                max_bytes,
            )
        except InvalidUploadError as exc:
            message = str(exc)
            status = 413 if "size limit" in message.lower() else 415
            raise HTTPException(status_code=status, detail=message) from exc

        request_id, request_dir = store.new_request()
        try:
            target = safe_join(request_dir, safe_name)
            target.write_bytes(payload)
            result = adapter.process(payload, safe_name, job_id=resolved_job_id)
        except AdapterSizeError as exc:
            raise HTTPException(status_code=413, detail=str(exc)) from exc
        except AdapterValidationError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except AdapterConfigurationError:
            logger.error("Remote processing is misconfigured.")
            raise HTTPException(
                status_code=500, detail="Remote processing is misconfigured."
            )
        except AdapterError:
            logger.error("Remote processing failed.")
            raise HTTPException(
                status_code=500, detail="The document could not be processed."
            )
        except Exception as exc:
            logger.error("Remote processing failed (%s).", type(exc).__name__)
            raise HTTPException(
                status_code=500, detail="The document could not be processed."
            ) from exc
        finally:
            if settings.retention_hours <= 0:
                store.remove(request_id)

        return JSONResponse(
            content=result.model_dump(mode="json"),
            headers={
                "X-Contract-Version": result.contract_version,
                "Cache-Control": "no-store",
            },
        )

    return app


def _read_limited(file: UploadFile, max_bytes: int) -> bytes:
    """Read an uploaded file into memory while enforcing a maximum byte limit."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = file.file.read(CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise AdapterSizeError(
                f"The upload exceeds the {max_bytes // (1024 * 1024)} MB limit."
            )
        chunks.append(chunk)
    if total == 0:
        raise AdapterValidationError("The uploaded file is empty.")
    return b"".join(chunks)
