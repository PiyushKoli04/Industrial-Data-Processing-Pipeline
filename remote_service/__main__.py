"""Run the remote service locally: ``python -m remote_service``."""

from __future__ import annotations

import uvicorn

from remote_service.settings import RemoteSettings


def main() -> None:
    settings = RemoteSettings()
    # The service binds to loopback by default. A reverse proxy terminates TLS
    # and is the only public listener; see docs/online_mode.md.
    uvicorn.run(
        "remote_service.main:app",
        host=settings.host,
        port=settings.port,
        proxy_headers=True,
        access_log=False,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
