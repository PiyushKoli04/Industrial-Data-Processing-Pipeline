"""Production WSGI entrypoint for Render and other hosts.

Render sets ``PORT`` and expects the process to bind ``0.0.0.0``. Waitress is a
production-grade WSGI server and works on both Linux and Windows. The app keeps
one process on purpose: the job queue lives in-process and SQLite does not need
cross-process coordination.
"""

from __future__ import annotations

import os

from waitress import serve

from app import create_app
from services.cleanup import start_cleanup_worker, sweep_expired
from services.runner import recover_jobs

app = create_app()
sweep_expired(app)
start_cleanup_worker(app)
recover_jobs(app)


def main() -> None:
    """Start the Waitress WSGI server on 0.0.0.0 with the configured port."""
    port = int(os.environ.get("PORT", "5000"))
    threads = max(2, int(os.environ.get("WEB_THREADS", "4")))
    serve(
        app,
        host="0.0.0.0",
        port=port,
        threads=threads,
        channel_timeout=300,
    )


if __name__ == "__main__":
    main()
