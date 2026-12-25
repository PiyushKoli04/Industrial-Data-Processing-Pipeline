"""Run the ML service locally: ``python -m ml_service``."""

from __future__ import annotations

import uvicorn

from ml.config import load_ml_settings
from ml_service.app import create_ml_app


def main() -> None:
    """Start the ML analysis FastAPI service with Uvicorn."""
    settings = load_ml_settings()
    application = create_ml_app(settings)
    uvicorn.run(
        application,
        host=settings.host,
        port=settings.port,
        log_level=settings.log_level.lower(),
    )


if __name__ == "__main__":
    main()
