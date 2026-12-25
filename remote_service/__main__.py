"""Run the remote service locally: ``python -m remote_service``."""

from __future__ import annotations

import os

import uvicorn

from remote_service.settings import RemoteSettings


def main() -> None:
    """Run the remote processing FastAPI service with Uvicorn."""
    settings = RemoteSettings()
    # Locally the service binds to loopback and a reverse proxy terminates TLS.
    # On Render it must bind 0.0.0.0 and use Render's assigned PORT.
    host = "0.0.0.0" if os.environ.get("RENDER") else settings.host
    port = int(os.environ.get("PORT") or settings.port)
    uvicorn.run(
        "remote_service.main:app",
        host=host,
        port=port,
        proxy_headers=True,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
