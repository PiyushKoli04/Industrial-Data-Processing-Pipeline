"""ASGI entry point for ``uvicorn remote_service.main:app``."""

from __future__ import annotations

from remote_service.app import create_remote_app

app = create_remote_app()
