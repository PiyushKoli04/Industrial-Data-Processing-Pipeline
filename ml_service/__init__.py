"""Standalone FastAPI service for on-demand ML document analysis."""

from .app import SERVICE_VERSION, create_ml_app

__all__ = ["SERVICE_VERSION", "create_ml_app"]
