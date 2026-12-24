from __future__ import annotations

import re
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from flask import current_app, g

STATUS_ORDER = ["queued", "processing", "review", "ready", "exported", "failed", "expired"]

JOBS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    file_name TEXT NOT NULL,
    stored_name TEXT,
    file_ext TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued'
        CHECK (status IN ('queued', 'processing', 'review', 'ready', 'exported', 'failed', 'expired')),
    progress INTEGER NOT NULL DEFAULT 0,
    pages INTEGER NOT NULL DEFAULT 0,
    confidence REAL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    result_path TEXT,
    error TEXT,
    is_sample INTEGER NOT NULL DEFAULT 0,
    processing_mode TEXT NOT NULL DEFAULT 'offline',
    fallback_available INTEGER NOT NULL DEFAULT 0,
    consent_at TEXT,
    document_type TEXT,
    document_type_confidence REAL,
    stage TEXT,
    page_current INTEGER NOT NULL DEFAULT 0,
    page_total INTEGER NOT NULL DEFAULT 0,
    error_message TEXT,
    review_status TEXT NOT NULL DEFAULT 'needs_review',
    auto_approved INTEGER NOT NULL DEFAULT 0,
    version INTEGER NOT NULL DEFAULT 1
);
"""

SCHEMA = JOBS_TABLE_SQL + """
CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);

CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    schema_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verified_records (
    id TEXT PRIMARY KEY,
    document_type TEXT NOT NULL,
    field_key TEXT NOT NULL,
    value TEXT NOT NULL,
    source_job_id TEXT,
    verified_by TEXT,
    verified_at TEXT NOT NULL,
    notes TEXT,
    UNIQUE (document_type, field_key, value)
);

CREATE INDEX IF NOT EXISTS idx_verified_records_lookup
    ON verified_records (document_type, field_key);
"""


def get_db() -> sqlite3.Connection:
    if "db" not in g:
        db_path = Path(current_app.config["DATA_DIR"]) / "app.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        g.db = connection
    return g.db


def close_db(_exception: BaseException | None = None) -> None:
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_db() -> None:
    db = get_db()
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    _migrate_jobs(db)
    db.commit()


_JOB_COLUMN_MIGRATIONS = {
    "stored_name": "TEXT",
    "processing_mode": "TEXT NOT NULL DEFAULT 'offline'",
    "fallback_available": "INTEGER NOT NULL DEFAULT 0",
    "consent_at": "TEXT",
    "document_type": "TEXT",
    "document_type_confidence": "REAL",
    "stage": "TEXT",
    "page_current": "INTEGER NOT NULL DEFAULT 0",
    "page_total": "INTEGER NOT NULL DEFAULT 0",
    "error_message": "TEXT",
    "review_status": "TEXT NOT NULL DEFAULT 'needs_review'",
    "auto_approved": "INTEGER NOT NULL DEFAULT 0",
    "version": "INTEGER NOT NULL DEFAULT 1",
}


def _status_check_allows_ready(table_sql: str) -> bool:
    match = re.search(
        r"CHECK\s*\(\s*[\"'`\[]?status[\"'`\]]?\s+IN\s*\(([^)]*)\)\s*\)",
        table_sql,
        flags=re.IGNORECASE | re.DOTALL,
    )
    if match is not None:
        values = {
            part.strip().strip("'\"`").lower()
            for part in match.group(1).split(",")
        }
        return "ready" in values
    lower = table_sql.lower()
    return "check" not in lower or "ready" in lower


def _rebuild_jobs_table(db: sqlite3.Connection) -> None:
    """Recreate jobs with the current constraints while preserving its rows."""
    old_columns = [
        row["name"]
        for row in db.execute("PRAGMA table_info(jobs)").fetchall()
    ]
    db.execute("DROP TABLE IF EXISTS jobs_migration_old")
    db.execute("ALTER TABLE jobs RENAME TO jobs_migration_old")
    db.execute(JOBS_TABLE_SQL)
    new_columns = {
        row["name"]
        for row in db.execute("PRAGMA table_info(jobs)").fetchall()
    }
    columns = [name for name in old_columns if name in new_columns]
    quoted = ", ".join(f'"{name}"' for name in columns)
    db.execute(
        f"INSERT INTO jobs ({quoted}) SELECT {quoted} FROM jobs_migration_old"
    )
    db.execute("DROP TABLE jobs_migration_old")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_jobs_created_at "
        "ON jobs (created_at DESC)"
    )
    db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status)")


def _migrate_jobs(db: sqlite3.Connection) -> None:
    """Add columns introduced by later phases to an existing database."""
    columns = {
        row["name"]
        for row in db.execute("PRAGMA table_info(jobs)").fetchall()
    }
    for name, definition in _JOB_COLUMN_MIGRATIONS.items():
        if name not in columns:
            db.execute(f"ALTER TABLE jobs ADD COLUMN {name} {definition}")

    table = db.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'jobs'"
    ).fetchone()
    if table is not None and table["sql"] and not _status_check_allows_ready(
        table["sql"]
    ):
        _rebuild_jobs_table(db)


def connect_db(data_dir: str | Path) -> sqlite3.Connection:
    """Open an independent connection for a background worker thread."""
    path = Path(data_dir) / "app.db"
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=30)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 30000")
    return connection


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def create_job(
    job_id: str,
    file_name: str,
    file_ext: str,
    *,
    stored_name: str | None = None,
    processing_mode: str = "offline",
    consent_at: str | None = None,
) -> dict[str, Any]:
    now = _now()
    db = get_db()
    db.execute(
        """
        INSERT INTO jobs (
            id, file_name, stored_name, file_ext, status, progress, pages,
            created_at, updated_at, is_sample, processing_mode, consent_at,
            stage, page_current, page_total, error_message, review_status, auto_approved
        ) VALUES (?, ?, ?, ?, 'queued', 0, 0, ?, ?, 0, ?, ?, 'uploaded', 0, 0, NULL, 'needs_review', 0)
        """,
        (
            job_id,
            file_name,
            stored_name or file_name,
            file_ext,
            now,
            now,
            processing_mode,
            consent_at,
        ),
    )
    db.commit()
    job = get_job(job_id)
    if job is None:  # pragma: no cover - defensive
        raise RuntimeError("job was not created")
    return job


_UPDATE_FIELDS = {
    "status",
    "progress",
    "pages",
    "confidence",
    "updated_at",
    "result_path",
    "error",
    "error_message",
    "processing_mode",
    "fallback_available",
    "consent_at",
    "document_type",
    "document_type_confidence",
    "stage",
    "page_current",
    "page_total",
    "review_status",
    "auto_approved",
    "version",
}


def update_job_record(
    connection: sqlite3.Connection,
    job_id: str,
    **fields: Any,
) -> None:
    """Update a job through an explicit connection (safe in worker threads)."""
    updates = {key: value for key, value in fields.items() if key in _UPDATE_FIELDS}
    if not updates:
        return
    updates.setdefault("updated_at", _now())
    assignments = ", ".join(f"{key} = ?" for key in updates)
    connection.execute(
        f"UPDATE jobs SET {assignments} WHERE id = ?",
        (*updates.values(), job_id),
    )
    connection.commit()


def update_job(job_id: str, **fields: Any) -> None:
    update_job_record(get_db(), job_id, **fields)


def get_job_record(
    connection: sqlite3.Connection,
    job_id: str,
) -> dict[str, Any] | None:
    row = connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def recover_pending_jobs() -> list[str]:
    """Requeue jobs left mid-flight by a restart and return queued ids."""
    db = get_db()
    db.execute(
        """
        UPDATE jobs
        SET status = 'queued', progress = 0, result_path = NULL, error = NULL,
            updated_at = ?
        WHERE status = 'processing' AND is_sample = 0
        """,
        (_now(),),
    )
    ids = [
        row["id"]
        for row in db.execute(
            """
            SELECT id FROM jobs
            WHERE status = 'queued' AND is_sample = 0
            ORDER BY created_at ASC
            """
        ).fetchall()
    ]
    db.commit()
    return ids


def _rows(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [dict(row) for row in rows]


def _like_escape(value: str) -> str:
    return value.replace("~", "~~").replace("%", "~%").replace("_", "~_")


def list_jobs(
    date_str: str | None = None,
    search: str | None = None,
    status: str | None = None,
    limit: int = 50,
) -> list[dict[str, Any]]:
    where: list[str] = []
    params: list[Any] = []

    if date_str:
        where.append("substr(created_at, 1, 10) = ?")
        params.append(date_str)

    if search:
        where.append("file_name LIKE ? ESCAPE '~'")
        params.append(f"%{_like_escape(search)}%")

    if status and status in STATUS_ORDER:
        where.append("status = ?")
        params.append(status)

    sql = "SELECT * FROM jobs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ?"
    params.append(max(1, min(limit, 100)))

    return _rows(get_db().execute(sql, params).fetchall())


def get_job(job_id: str) -> dict[str, Any] | None:
    row = get_db().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def get_day_counts(start_date: str, end_date: str) -> dict[str, int]:
    rows = get_db().execute(
        """
        SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS count
        FROM jobs
        WHERE substr(created_at, 1, 10) BETWEEN ? AND ?
        GROUP BY day
        """,
        (start_date, end_date),
    ).fetchall()
    return {row["day"]: row["count"] for row in rows}


def get_stats() -> dict[str, Any]:
    db = get_db()
    status_counts = {status: 0 for status in STATUS_ORDER}
    for row in db.execute(
        "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status"
    ).fetchall():
        status_counts[row["status"]] = row["count"]

    totals = db.execute(
        """
        SELECT
            COUNT(*) AS total,
            COALESCE(SUM(pages), 0) AS pages,
            AVG(confidence) AS avg_confidence
        FROM jobs
        """
    ).fetchone()
    template_count = db.execute("SELECT COUNT(*) FROM templates").fetchone()[0]

    return {
        "total": totals["total"],
        "pages": totals["pages"],
        "avg_confidence": totals["avg_confidence"],
        "status_counts": status_counts,
        "templates": template_count,
    }


def list_templates() -> list[dict[str, Any]]:
    return _rows(
        get_db()
        .execute("SELECT * FROM templates ORDER BY created_at DESC, name ASC")
        .fetchall()
    )


def create_template(template_id: str, name: str, schema_json: str) -> dict[str, Any]:
    now = _now()
    db = get_db()
    db.execute(
        """
        INSERT INTO templates (id, name, schema_json, created_at)
        VALUES (?, ?, ?, ?)
        """,
        (template_id, name, schema_json, now),
    )
    db.commit()
    row = db.execute(
        "SELECT * FROM templates WHERE id = ?", (template_id,)
    ).fetchone()
    if row is None:  # pragma: no cover - defensive
        raise RuntimeError("template was not created")
    return dict(row)


def get_template(template_id: str) -> dict[str, Any] | None:
    row = get_db().execute(
        "SELECT * FROM templates WHERE id = ?", (template_id,)
    ).fetchone()
    return dict(row) if row else None


def delete_template(template_id: str) -> bool:
    cursor = get_db().execute("DELETE FROM templates WHERE id = ?", (template_id,))
    get_db().commit()
    return cursor.rowcount > 0


def get_setting(
    connection: sqlite3.Connection,
    key: str,
    default: str | None = None,
) -> str | None:
    """Read one persisted application setting through any connection."""
    row = connection.execute(
        "SELECT value FROM app_settings WHERE key = ?", (key,)
    ).fetchone()
    if row is None:
        return default
    return str(row["value"])


def set_setting(connection: sqlite3.Connection, key: str, value: str) -> None:
    """Persist one application setting through any connection."""
    connection.execute(
        """
        INSERT INTO app_settings (key, value) VALUES (?, ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
        """,
        (key, str(value)),
    )
    connection.commit()
