"""Local retention cleanup.

``RETENTION_HOURS`` is enforced here: jobs older than the configured window are
marked ``expired`` and their uploads, page images, results and exports are
removed. Templates and the SQLite database are never deleted. A value of ``0``
or less disables the sweep so a missing setting cannot wipe local data.

The sweep opens its own SQLite connection so it is safe to run from the
periodic cleanup thread as well as at process startup.
"""

from __future__ import annotations

import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from flask import Flask

from db import connect_db, update_job_record
from services.retention import effective_retention_hours
from services.storage import JOB_ID_PATTERN, UnsafePathError, safe_job_dir

EXPIRED_ERROR = "Removed after the retention period."


def _parse_created_at(value: Any) -> datetime | None:
    """Parse an ISO-8601 timestamp string, returning None if invalid."""
    try:
        return datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None


def _remove_tree(path: Path) -> bool:
    """Remove a file or directory and report whether it is gone."""
    if not path.exists():
        return True
    if path.is_dir():
        shutil.rmtree(path, ignore_errors=True)
    else:
        try:
            path.unlink()
        except OSError:
            return False
    return not path.exists()


def _remove_job_files(paths: dict[str, Path], job_id: str) -> tuple[int, int]:
    """Remove every artifact owned by one job.

    Returns ``(removed, errors)``. An error means an artifact survived the
    attempt; the caller must not mark the job expired or it would never retry.
    """
    removed = 0
    errors = 0
    for key in ("uploads", "pages"):
        try:
            path = safe_job_dir(paths[key], job_id)
        except (KeyError, UnsafePathError):
            continue
        if not path.exists():
            continue
        if _remove_tree(path):
            removed += 1
        else:
            errors += 1

    for key in ("results", "exports"):
        base = paths.get(key)
        if base is None or not Path(base).is_dir():
            continue
        candidates = list(Path(base).glob(f"{job_id}.*"))
        if key == "exports":
            candidates += list(Path(base).glob(f"batch_{job_id}.*"))
        for path in candidates:
            try:
                path.unlink()
            except OSError:
                errors += 1
                continue
            removed += 1
    return removed, errors


def sweep_expired(
    app: Flask,
    *,
    now: datetime | None = None,
    retention_hours: float | None = None,
) -> dict[str, int]:
    """Expire old jobs and delete their local artifacts.

    Returns counters for the startup log and tests:
    ``examined``, ``expired``, ``artifacts_removed`` and ``errors``.
    """
    base_hours = float(app.config.get("RETENTION_HOURS", 24))
    hours = float(base_hours if retention_hours is None else retention_hours)
    counts = {"examined": 0, "expired": 0, "artifacts_removed": 0, "errors": 0}
    if hours <= 0:
        return counts

    current = now or datetime.now()
    max_user_days = int(app.config.get("MAX_USER_RETENTION_DAYS", 90) or 90)
    paths = app.config["PATHS"]
    connection = connect_db(app.config["DATA_DIR"])
    try:
        rows = connection.execute(
            """
            SELECT j.id, j.created_at, u.retention_days AS user_retention_days
            FROM jobs j
            LEFT JOIN users u ON u.id = j.user_id
            WHERE j.status != 'expired' AND j.is_sample = 0
            ORDER BY j.created_at ASC
            """
        ).fetchall()
        for row in rows:
            counts["examined"] += 1
            created = _parse_created_at(row["created_at"])
            if created is None:
                continue
            row_hours = hours
            if retention_hours is None:
                row_hours = effective_retention_hours(
                    base_hours,
                    row["user_retention_days"],
                    max_user_days,
                )
            cutoff = current - timedelta(hours=row_hours)
            if created > cutoff:
                continue

            job_id = str(row["id"])
            if not JOB_ID_PATTERN.fullmatch(job_id):
                counts["errors"] += 1
                continue

            try:
                removed, leftover = _remove_job_files(paths, job_id)
                if leftover:
                    counts["artifacts_removed"] += removed
                    counts["errors"] += leftover
                    app.logger.warning(
                        "Retention cleanup left %s artifact(s) for job %s; "
                        "it will retry on the next sweep.",
                        leftover,
                        job_id,
                    )
                    continue
                update_job_record(
                    connection,
                    job_id,
                    status="expired",
                    progress=0,
                    result_path=None,
                    error=EXPIRED_ERROR,
                    fallback_available=0,
                )
            except Exception:
                counts["errors"] += 1
                app.logger.exception(
                    "Retention cleanup failed for job %s.", job_id
                )
                continue

            counts["expired"] += 1
            counts["artifacts_removed"] += removed
    finally:
        connection.close()
    return counts


def start_cleanup_worker(app: Flask) -> threading.Thread | None:
    """Start a daemon thread that sweeps expired jobs every interval.

    ``CLEANUP_INTERVAL_MINUTES=0`` disables the periodic thread. Startup
    callers should still run one :func:`sweep_expired` call explicitly.
    """
    interval = int(app.config.get("CLEANUP_INTERVAL_MINUTES", 60) or 0)
    if interval <= 0:
        return None

    def loop() -> None:
        """Periodically sleep and sweep expired jobs in the background."""
        while True:
            time.sleep(interval * 60)
            try:
                counts = sweep_expired(app)
            except Exception:
                app.logger.exception("Retention cleanup sweep failed.")
                continue
            if counts["expired"]:
                app.logger.info(
                    "Retention cleanup expired %s job(s) and removed %s artifact(s).",
                    counts["expired"],
                    counts["artifacts_removed"],
                )

    thread = threading.Thread(
        target=loop,
        name="docu-sheet-cleanup",
        daemon=True,
    )
    thread.start()
    return thread


def delete_job_files(job_id: str, data_dir: Path | str) -> int:
    """Delete all artifacts for a job immediately; return the removed count."""
    paths = {
        "uploads": Path(data_dir) / "uploads",
        "pages": Path(data_dir) / "pages",
        "results": Path(data_dir) / "results",
        "exports": Path(data_dir) / "exports",
    }
    removed, _errors = _remove_job_files(paths, job_id)
    return removed
