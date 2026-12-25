"""Temporary upload storage with an explicit retention policy.

The remote service does not keep result JSON or logs of document contents.
Uploads are deleted immediately after processing when ``retention_hours`` is
zero (the default). A positive value keeps only the uploaded source file for
the configured window, and every request/startup sweeps expired entries.
"""

from __future__ import annotations

import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path

from services.storage import safe_join


class RemoteStore:
    def __init__(self, root: Path, retention_hours: float) -> None:
        """Initialize the temporary upload store with a retention window."""
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.retention_hours = max(0.0, float(retention_hours))

    def new_request(self) -> tuple[str, Path]:
        """Create and return a unique request ID and its temporary directory."""
        request_id = uuid.uuid4().hex
        request_dir = safe_join(self.root, request_id)
        request_dir.mkdir(parents=True, exist_ok=False)
        return request_id, request_dir

    def remove(self, request_id: str) -> None:
        """Delete the temporary directory for a request ID, ignoring errors."""
        try:
            request_dir = safe_join(self.root, request_id)
        except Exception:  # noqa: BLE001 - invalid ids are simply ignored
            return
        shutil.rmtree(request_dir, ignore_errors=True)

    def cleanup_expired(self, now: datetime | None = None) -> int:
        """Delete request directories older than the retention window.

        With zero retention a one-minute grace period prevents a sweep from
        deleting a request that another worker is still writing. Completed
        requests are removed immediately in a ``finally`` block.
        """
        now = now or datetime.now()
        if self.retention_hours <= 0:
            cutoff = now - timedelta(seconds=60)
        else:
            cutoff = now - timedelta(hours=self.retention_hours)
        removed = 0
        for entry in self.root.iterdir():
            if not entry.is_dir():
                continue
            try:
                modified = datetime.fromtimestamp(entry.stat().st_mtime)
            except OSError:
                continue
            if modified <= cutoff:
                shutil.rmtree(entry, ignore_errors=True)
                removed += 1
        return removed
