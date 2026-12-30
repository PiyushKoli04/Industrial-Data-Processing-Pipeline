from __future__ import annotations

import re
import sqlite3
import uuid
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
    version INTEGER NOT NULL DEFAULT 1,
    label TEXT,
    user_id INTEGER
);
"""

_USERS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    firebase_uid TEXT NOT NULL UNIQUE,
    email TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    picture TEXT NOT NULL DEFAULT '',
    avatar_filename TEXT,
    default_template_id TEXT,
    low_confidence_threshold REAL,
    retention_days INTEGER,
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    last_login_at TEXT
);
"""

SCHEMA = JOBS_TABLE_SQL + """
CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);

CREATE TABLE IF NOT EXISTS templates (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    schema_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    user_id INTEGER
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verified_records (
    id TEXT PRIMARY KEY,
    user_id INTEGER,
    document_type TEXT NOT NULL,
    field_key TEXT NOT NULL,
    value TEXT NOT NULL,
    source_job_id TEXT,
    verified_by TEXT,
    verified_at TEXT NOT NULL,
    notes TEXT,
    UNIQUE (user_id, document_type, field_key, value)
);

CREATE INDEX IF NOT EXISTS idx_verified_records_lookup
    ON verified_records (document_type, field_key);
""" + _USERS_TABLE_SQL + """
CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_nocase
    ON users (email COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS local_credentials (
    user_id INTEGER PRIMARY KEY,
    password_hash TEXT NOT NULL,
    email_verified_at TEXT,
    pending_email TEXT,
    auth_version INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS email_tokens (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    purpose TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    new_email TEXT,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_email_tokens_user_purpose
    ON email_tokens (user_id, purpose);
CREATE INDEX IF NOT EXISTS idx_email_tokens_hash
    ON email_tokens (token_hash);

CREATE TABLE IF NOT EXISTS login_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    attempted_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_login_failures_email
    ON login_failures (email, attempted_at);
"""


def get_db() -> sqlite3.Connection:
    """Return the request-scoped SQLite connection, opening it if needed."""
    if "db" not in g:
        db_path = Path(current_app.config["DATA_DIR"]) / "app.db"
        db_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(db_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        g.db = connection
    return g.db


def close_db(_exception: BaseException | None = None) -> None:
    """Close the request-scoped SQLite connection if one is open."""
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def init_db() -> None:
    """Initialize database tables, WAL mode, and schema migrations."""
    db = get_db()
    db.execute("PRAGMA journal_mode = WAL")
    db.executescript(SCHEMA)
    _migrate_jobs(db)
    _migrate_templates(db)
    _migrate_verified_records(db)
    _migrate_users(db)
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
    "label": "TEXT",
    "user_id": "INTEGER",
}


def _status_check_allows_ready(table_sql: str) -> bool:
    """Return whether the jobs table status CHECK constraint permits 'ready'."""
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
    db.execute("CREATE INDEX IF NOT EXISTS idx_jobs_user_id ON jobs (user_id)")


def _migrate_templates(db: sqlite3.Connection) -> None:
    """Add user ownership column and index to an existing templates table."""
    columns = {
        row["name"]
        for row in db.execute("PRAGMA table_info(templates)").fetchall()
    }
    if "user_id" not in columns:
        db.execute("ALTER TABLE templates ADD COLUMN user_id INTEGER")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_templates_user_id ON templates (user_id)"
    )


_VERIFIED_RECORDS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS verified_records (
    id TEXT PRIMARY KEY,
    user_id INTEGER,
    document_type TEXT NOT NULL,
    field_key TEXT NOT NULL,
    value TEXT NOT NULL,
    source_job_id TEXT,
    verified_by TEXT,
    verified_at TEXT NOT NULL,
    notes TEXT,
    UNIQUE (user_id, document_type, field_key, value)
);
"""


def _migrate_verified_records(db: sqlite3.Connection) -> None:
    """Add user_id and make verified-record uniqueness per user on older DBs."""
    table = db.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' "
        "AND name = 'verified_records'"
    ).fetchone()
    if table is not None and table["sql"]:
        old_columns = [
            row["name"]
            for row in db.execute("PRAGMA table_info(verified_records)").fetchall()
        ]
        normalized = re.sub(r"\s+", "", str(table["sql"]).lower())
        if (
            "user_id" not in old_columns
            or "unique(user_id,document_type,field_key,value)" not in normalized
        ):
            db.execute("DROP TABLE IF EXISTS verified_records_migration_old")
            db.execute(
                "ALTER TABLE verified_records RENAME TO verified_records_migration_old"
            )
            db.execute(_VERIFIED_RECORDS_TABLE_SQL)
            new_columns = {
                row["name"]
                for row in db.execute("PRAGMA table_info(verified_records)").fetchall()
            }
            columns = [name for name in old_columns if name in new_columns]
            quoted = ", ".join(f'"{name}"' for name in columns)
            db.execute(
                f"INSERT INTO verified_records ({quoted}) "
                f"SELECT {quoted} FROM verified_records_migration_old"
            )
            db.execute("DROP TABLE verified_records_migration_old")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_verified_records_lookup "
        "ON verified_records (document_type, field_key)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_verified_records_user "
        "ON verified_records (user_id, document_type, field_key)"
    )
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_verified_records_unique_legacy "
        "ON verified_records (document_type, field_key, value) "
        "WHERE user_id IS NULL"
    )


_USER_COLUMN_MIGRATIONS = {
    "avatar_filename": "TEXT",
    "default_template_id": "TEXT",
    "low_confidence_threshold": "REAL",
    "retention_days": "INTEGER",
    "is_admin": "INTEGER NOT NULL DEFAULT 0",
}


def _users_table_needs_rebuild(db: sqlite3.Connection) -> bool:
    """Return whether an existing users table uses the old local-auth schema."""
    info = db.execute("PRAGMA table_info(users)").fetchall()
    if not info:
        return False
    columns = {row["name"] for row in info}
    id_type = next(
        (str(row["type"] or "").upper() for row in info if row["name"] == "id"),
        "",
    )
    return (
        "firebase_uid" not in columns
        or "picture" not in columns
        or "last_login_at" not in columns
        or "password_hash" in columns
        or "INT" not in id_type
    )


def _rebuild_users_table(db: sqlite3.Connection) -> dict[str, int]:
    """Convert a local-password users table to the Firebase-backed schema."""
    old_rows = [
        dict(row)
        for row in db.execute("SELECT * FROM users ORDER BY rowid").fetchall()
    ]
    db.execute("DROP TABLE IF EXISTS users_migration_old")
    db.execute("ALTER TABLE users RENAME TO users_migration_old")
    db.execute(_USERS_TABLE_SQL)
    now = _now()
    id_map: dict[str, int] = {}
    email_owner: dict[str, int] = {}
    firebase_uids: set[str] = set()
    for position, old in enumerate(old_rows, start=1):
        old_id = old.get("id")
        old_key = str(old_id) if old_id is not None else f"__missing_{position}"
        email = str(old.get("email") or "").strip()
        normalized_email = email.lower()
        if not normalized_email:
            normalized_email = f"legacy-{position}@invalid.local"
            email = normalized_email
        existing_id = email_owner.get(normalized_email)
        if existing_id is not None:
            # Merge case-insensitive duplicate accounts into the first row.
            id_map[old_key] = existing_id
            continue
        firebase_uid = str(old.get("firebase_uid") or "").strip()
        if not firebase_uid or firebase_uid in firebase_uids:
            firebase_uid = f"legacy:{old_key}"
            suffix = 1
            while firebase_uid in firebase_uids:
                suffix += 1
                firebase_uid = f"legacy:{old_key}:{suffix}"
        firebase_uids.add(firebase_uid)
        created_at = str(old.get("created_at") or now)
        updated_at = str(old.get("updated_at") or created_at)
        cursor = db.execute(
            """
            INSERT INTO users (
                firebase_uid, email, name, picture, avatar_filename,
                default_template_id, low_confidence_threshold, retention_days,
                is_admin, created_at, updated_at, last_login_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                firebase_uid,
                email,
                str(old.get("name") or ""),
                str(old.get("picture") or ""),
                old.get("avatar_filename"),
                old.get("default_template_id"),
                old.get("low_confidence_threshold"),
                old.get("retention_days"),
                1 if old.get("is_admin") else 0,
                created_at,
                updated_at,
                old.get("last_login_at"),
            ),
        )
        new_id = int(cursor.lastrowid)
        id_map[old_key] = new_id
        email_owner[normalized_email] = new_id
        # Preserve local password credentials that used to live on users.
        if old.get("password_hash"):
            db.execute(
                """
                INSERT OR REPLACE INTO local_credentials (
                    user_id, password_hash, email_verified_at, pending_email,
                    auth_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    new_id,
                    old["password_hash"],
                    old.get("email_verified_at"),
                    old.get("pending_email"),
                    int(old.get("auth_version") or 1),
                    created_at,
                    updated_at,
                ),
            )
    for table in ("jobs", "templates", "verified_records"):
        for old_key, new_id in id_map.items():
            db.execute(
                f"UPDATE {table} SET user_id = ? WHERE user_id = ?",
                (new_id, old_key),
            )
    db.execute("DROP TABLE users_migration_old")
    db.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email_nocase "
        "ON users (email COLLATE NOCASE)"
    )
    return id_map


_EMAIL_TOKENS_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS email_tokens (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    purpose TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    new_email TEXT,
    expires_at TEXT NOT NULL,
    used_at TEXT,
    created_at TEXT NOT NULL
);
"""

_LOGIN_FAILURES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS login_failures (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL,
    ip TEXT NOT NULL DEFAULT '',
    attempted_at TEXT NOT NULL
);
"""


def _migrate_local_auth_tables(
    db: sqlite3.Connection, id_map: dict[str, int] | None = None
) -> None:
    """Convert legacy TEXT-id local-auth token/lockout tables in place."""
    token_info = db.execute("PRAGMA table_info(email_tokens)").fetchall()
    token_columns = {row["name"] for row in token_info}
    user_id_type = next(
        (
            str(row["type"] or "").upper()
            for row in token_info
            if row["name"] == "user_id"
        ),
        "",
    )
    expected_tokens = {
        "id",
        "user_id",
        "purpose",
        "token_hash",
        "new_email",
        "expires_at",
        "used_at",
        "created_at",
    }
    if token_info and (
        "INT" not in user_id_type or not expected_tokens.issubset(token_columns)
    ):
        old_rows = [dict(row) for row in db.execute("SELECT * FROM email_tokens")]
        db.execute("DROP TABLE IF EXISTS email_tokens_migration_old")
        db.execute("ALTER TABLE email_tokens RENAME TO email_tokens_migration_old")
        db.execute(_EMAIL_TOKENS_TABLE_SQL)
        for old in old_rows:
            old_user_id = str(old.get("user_id") or "")
            mapped: int | None = None
            if id_map and old_user_id in id_map:
                mapped = id_map[old_user_id]
            else:
                if old_user_id.isdigit():
                    candidate = db.execute(
                        "SELECT id FROM users WHERE id = ?", (int(old_user_id),)
                    ).fetchone()
                    if candidate is not None:
                        mapped = int(candidate["id"])
                if mapped is None and old_user_id:
                    candidate = db.execute(
                        "SELECT id FROM users WHERE firebase_uid = ?",
                        (f"legacy:{old_user_id}",),
                    ).fetchone()
                    if candidate is not None:
                        mapped = int(candidate["id"])
            if mapped is None:
                continue
            db.execute(
                """
                INSERT OR IGNORE INTO email_tokens (
                    id, user_id, purpose, token_hash, new_email,
                    expires_at, used_at, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    old.get("id"),
                    mapped,
                    old.get("purpose"),
                    old.get("token_hash"),
                    old.get("new_email"),
                    old.get("expires_at"),
                    old.get("used_at"),
                    old.get("created_at"),
                ),
            )
        db.execute("DROP TABLE email_tokens_migration_old")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_email_tokens_user_purpose "
        "ON email_tokens (user_id, purpose)"
    )
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_email_tokens_hash ON email_tokens (token_hash)"
    )

    failure_info = db.execute("PRAGMA table_info(login_failures)").fetchall()
    failure_columns = {row["name"] for row in failure_info}
    expected_failures = {"id", "email", "ip", "attempted_at"}
    if failure_info and not expected_failures.issubset(failure_columns):
        db.execute("DROP TABLE IF EXISTS login_failures_migration_old")
        db.execute("ALTER TABLE login_failures RENAME TO login_failures_migration_old")
        db.execute(_LOGIN_FAILURES_TABLE_SQL)
        db.execute("DROP TABLE login_failures_migration_old")
    db.execute(
        "CREATE INDEX IF NOT EXISTS idx_login_failures_email "
        "ON login_failures (email, attempted_at)"
    )


def _migrate_users(db: sqlite3.Connection) -> None:
    """Add profile, preference and admin columns to an existing users table."""
    id_map: dict[str, int] | None = None
    if _users_table_needs_rebuild(db):
        id_map = _rebuild_users_table(db)
    columns = {
        row["name"]
        for row in db.execute("PRAGMA table_info(users)").fetchall()
    }
    for name, definition in _USER_COLUMN_MIGRATIONS.items():
        if name not in columns:
            db.execute(f"ALTER TABLE users ADD COLUMN {name} {definition}")
    _migrate_local_auth_tables(db, id_map)


def current_user_id() -> int | None:
    """Return the signed-in user's ID, or None when user auth is inactive."""
    user = getattr(g, "user", None)
    if user and user.get("id") is not None:
        return int(user["id"])
    return None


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
    """Return the current local timestamp formatted as an ISO string."""
    return datetime.now().isoformat(timespec="seconds")


def create_job(
    job_id: str,
    file_name: str,
    file_ext: str,
    *,
    stored_name: str | None = None,
    processing_mode: str = "offline",
    consent_at: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Insert a new queued job row and return it as a dictionary."""
    now = _now()
    owner_id = user_id if user_id is not None else current_user_id()
    db = get_db()
    db.execute(
        """
        INSERT INTO jobs (
            id, file_name, stored_name, file_ext, status, progress, pages,
            created_at, updated_at, is_sample, processing_mode, consent_at,
            stage, page_current, page_total, error_message, review_status,
            auto_approved, user_id
        ) VALUES (?, ?, ?, ?, 'queued', 0, 0, ?, ?, 0, ?, ?, 'uploaded', 0, 0, NULL, 'needs_review', 0, ?)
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
            owner_id,
        ),
    )
    db.commit()
    job = get_job(job_id, user_id=owner_id)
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
    "label",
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


def update_job(
    job_id: str,
    *,
    user_id: int | None = None,
    **fields: Any,
) -> None:
    """Update a job, optionally restricted to its owning user."""
    if user_id is None:
        update_job_record(get_db(), job_id, **fields)
        return
    updates = {key: value for key, value in fields.items() if key in _UPDATE_FIELDS}
    if not updates:
        return
    updates.setdefault("updated_at", _now())
    assignments = ", ".join(f"{key} = ?" for key in updates)
    get_db().execute(
        f"UPDATE jobs SET {assignments} WHERE id = ? AND user_id = ?",
        (*updates.values(), job_id, user_id),
    )
    get_db().commit()


def get_job_record(
    connection: sqlite3.Connection,
    job_id: str,
) -> dict[str, Any] | None:
    """Fetch a single job row as a dict using the provided connection."""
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
    """Convert a list of SQLite rows into plain dictionaries."""
    return [dict(row) for row in rows]


def _like_escape(value: str) -> str:
    """Escape LIKE wildcard characters using '~' as the escape character."""
    return value.replace("~", "~~").replace("%", "~%").replace("_", "~_")


def _job_where(
    *,
    user_id: int | None = None,
    date_str: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    search: str | None = None,
    status: str | None = None,
    exported: bool | None = None,
) -> tuple[list[str], list[Any]]:
    """Build shared job WHERE clauses and parameters for listing and counts."""
    where: list[str] = []
    params: list[Any] = []

    if user_id is not None:
        where.append("user_id = ?")
        params.append(user_id)

    if date_str:
        where.append("substr(created_at, 1, 10) = ?")
        params.append(date_str)

    if date_from:
        where.append("substr(created_at, 1, 10) >= ?")
        params.append(date_from)

    if date_to:
        where.append("substr(created_at, 1, 10) <= ?")
        params.append(date_to)

    if search:
        where.append(
            "(file_name LIKE ? ESCAPE '~' OR COALESCE(label, '') LIKE ? ESCAPE '~')"
        )
        pattern = f"%{_like_escape(search)}%"
        params.extend([pattern, pattern])

    if status and status in STATUS_ORDER:
        where.append("status = ?")
        params.append(status)

    if exported is True:
        where.append("status = 'exported'")
    elif exported is False:
        where.append("status != 'exported'")

    return where, params


def list_jobs(
    date_str: str | None = None,
    search: str | None = None,
    status: str | None = None,
    limit: int = 50,
    *,
    user_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    exported: bool | None = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """Query jobs filtered by optional date, search, status, owner and page."""
    owner_id = user_id if user_id is not None else current_user_id()
    where, params = _job_where(
        user_id=owner_id,
        date_str=date_str,
        date_from=date_from,
        date_to=date_to,
        search=search,
        status=status,
        exported=exported,
    )
    sql = "SELECT * FROM jobs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?"
    params.append(max(1, min(limit, 100)))
    params.append(max(0, int(offset)))

    return _rows(get_db().execute(sql, params).fetchall())


def count_jobs(
    date_str: str | None = None,
    search: str | None = None,
    status: str | None = None,
    *,
    user_id: int | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    exported: bool | None = None,
) -> int:
    """Count jobs matching the same filters as list_jobs for pagination."""
    owner_id = user_id if user_id is not None else current_user_id()
    where, params = _job_where(
        user_id=owner_id,
        date_str=date_str,
        date_from=date_from,
        date_to=date_to,
        search=search,
        status=status,
        exported=exported,
    )
    sql = "SELECT COUNT(*) FROM jobs"
    if where:
        sql += " WHERE " + " AND ".join(where)
    return int(get_db().execute(sql, params).fetchone()[0])


def get_job(job_id: str, user_id: int | None = None) -> dict[str, Any] | None:
    """Return a single job row by ID scoped to the current user, or None."""
    owner_id = user_id if user_id is not None else current_user_id()
    if owner_id is not None:
        row = get_db().execute(
            "SELECT * FROM jobs WHERE id = ? AND user_id = ?", (job_id, owner_id)
        ).fetchone()
    else:
        row = get_db().execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
    return dict(row) if row else None


def get_user_job(job_id: str, user_id: int) -> dict[str, Any] | None:
    """Return a job only when it belongs to ``user_id``."""
    return get_job(job_id, user_id=user_id)


def delete_user_job_row(job_id: str, user_id: int | None) -> bool:
    """Delete one job row owned by ``user_id`` and report whether it existed."""
    if user_id is None:
        cursor = get_db().execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    else:
        cursor = get_db().execute(
            "DELETE FROM jobs WHERE id = ? AND user_id = ?", (job_id, user_id)
        )
    get_db().commit()
    return cursor.rowcount > 0


def claim_legacy_data(user_id: int) -> dict[str, int]:
    """Assign unowned legacy rows to ``user_id`` once."""
    db = get_db()
    jobs = db.execute(
        "UPDATE jobs SET user_id = ? WHERE user_id IS NULL", (user_id,)
    ).rowcount
    templates = db.execute(
        "UPDATE templates SET user_id = ? WHERE user_id IS NULL", (user_id,)
    ).rowcount
    records = db.execute(
        "UPDATE verified_records SET user_id = ? WHERE user_id IS NULL", (user_id,)
    ).rowcount
    db.commit()
    return {"jobs": jobs, "templates": templates, "verified_records": records}


def count_legacy_data() -> dict[str, int]:
    """Count unowned legacy jobs and templates awaiting claiming."""
    db = get_db()
    return {
        "jobs": int(
            db.execute("SELECT COUNT(*) FROM jobs WHERE user_id IS NULL").fetchone()[0]
        ),
        "templates": int(
            db.execute(
                "SELECT COUNT(*) FROM templates WHERE user_id IS NULL"
            ).fetchone()[0]
        ),
    }


def get_day_counts(
    start_date: str, end_date: str, user_id: int | None = None
) -> dict[str, int]:
    """Return job counts grouped by YYYY-MM-DD within the given date range."""
    owner_id = user_id if user_id is not None else current_user_id()
    if owner_id is not None:
        rows = get_db().execute(
            """
            SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS count
            FROM jobs
            WHERE user_id = ? AND substr(created_at, 1, 10) BETWEEN ? AND ?
            GROUP BY day
            """,
            (owner_id, start_date, end_date),
        ).fetchall()
    else:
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


def get_stats(user_id: int | None = None) -> dict[str, Any]:
    """Return aggregate job counts, page totals, average confidence, and templates."""
    db = get_db()
    owner_id = user_id if user_id is not None else current_user_id()
    status_counts = {status: 0 for status in STATUS_ORDER}
    if owner_id is not None:
        for row in db.execute(
            "SELECT status, COUNT(*) AS count FROM jobs WHERE user_id = ? GROUP BY status",
            (owner_id,),
        ).fetchall():
            status_counts[row["status"]] = row["count"]
        totals = db.execute(
            """
            SELECT
                COUNT(*) AS total,
                COALESCE(SUM(pages), 0) AS pages,
                AVG(confidence) AS avg_confidence
            FROM jobs WHERE user_id = ?
            """,
            (owner_id,),
        ).fetchone()
        template_count = db.execute(
            "SELECT COUNT(*) FROM templates WHERE user_id = ?", (owner_id,)
        ).fetchone()[0]
    else:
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


def list_templates(user_id: int | None = None) -> list[dict[str, Any]]:
    """Return all saved templates for the current user ordered by creation time."""
    owner_id = user_id if user_id is not None else current_user_id()
    if owner_id is not None:
        return _rows(
            get_db()
            .execute(
                "SELECT * FROM templates WHERE user_id = ? ORDER BY created_at DESC, name ASC",
                (owner_id,),
            )
            .fetchall()
        )
    return _rows(
        get_db()
        .execute("SELECT * FROM templates ORDER BY created_at DESC, name ASC")
        .fetchall()
    )


def create_template(
    template_id: str,
    name: str,
    schema_json: str,
    user_id: int | None = None,
) -> dict[str, Any]:
    """Insert a new template row and return it as a dictionary."""
    now = _now()
    owner_id = user_id if user_id is not None else current_user_id()
    db = get_db()
    db.execute(
        """
        INSERT INTO templates (id, name, schema_json, created_at, user_id)
        VALUES (?, ?, ?, ?, ?)
        """,
        (template_id, name, schema_json, now, owner_id),
    )
    db.commit()
    row = db.execute(
        "SELECT * FROM templates WHERE id = ?", (template_id,)
    ).fetchone()
    if row is None:  # pragma: no cover - defensive
        raise RuntimeError("template was not created")
    return dict(row)


def get_template(
    template_id: str, user_id: int | None = None
) -> dict[str, Any] | None:
    """Return a single template row by ID scoped to the current user, or None."""
    owner_id = user_id if user_id is not None else current_user_id()
    if owner_id is not None:
        row = get_db().execute(
            "SELECT * FROM templates WHERE id = ? AND user_id = ?",
            (template_id, owner_id),
        ).fetchone()
    else:
        row = get_db().execute(
            "SELECT * FROM templates WHERE id = ?", (template_id,)
        ).fetchone()
    return dict(row) if row else None


def delete_template(template_id: str, user_id: int | None = None) -> bool:
    """Delete a template by ID scoped to the current user and return success."""
    owner_id = user_id if user_id is not None else current_user_id()
    if owner_id is not None:
        cursor = get_db().execute(
            "DELETE FROM templates WHERE id = ? AND user_id = ?",
            (template_id, owner_id),
        )
    else:
        cursor = get_db().execute(
            "DELETE FROM templates WHERE id = ?", (template_id,)
        )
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


def _normalize_user_email(email: Any) -> str:
    """Normalize an account email address for case-insensitive lookup."""
    return str(email or "").strip().lower()


def _local_credentials_for(user_id: int) -> dict[str, Any] | None:
    """Return the local-auth credential row for a user, if present."""
    try:
        row = get_db().execute(
            "SELECT * FROM local_credentials WHERE user_id = ?", (int(user_id),)
        ).fetchone()
    except (sqlite3.Error, TypeError, ValueError):
        return None
    return dict(row) if row is not None else None


def _merge_user_row(row: Any) -> dict[str, Any] | None:
    """Merge Firebase user columns with optional local credential fields."""
    if row is None:
        return None
    user = dict(row)
    creds = _local_credentials_for(int(user["id"]))
    firebase_uid = str(user.get("firebase_uid") or "")
    is_local_placeholder = firebase_uid.startswith(("local:", "legacy:"))
    if creds is not None:
        user["password_hash"] = creds.get("password_hash")
        user["email_verified_at"] = creds.get("email_verified_at")
        user["pending_email"] = creds.get("pending_email")
        user["auth_version"] = int(creds.get("auth_version") or 1)
    else:
        user["password_hash"] = None
        user["email_verified_at"] = None
        user["pending_email"] = None
        user["auth_version"] = 1
    has_firebase_identity = bool(firebase_uid) and not is_local_placeholder
    has_local_password = bool(user.get("password_hash"))
    user["has_local_password"] = has_local_password
    user["has_firebase_identity"] = has_firebase_identity
    user["auth_provider"] = (
        "google"
        if has_firebase_identity and not has_local_password
        else "local"
    )
    # Google verifies email addresses itself; local credentials track verification
    # explicitly. A linked account is considered verified when either is true.
    user["email_verified"] = bool(
        user.get("email_verified_at") or has_firebase_identity
    )
    user["is_firebase_user"] = has_firebase_identity
    return user


def get_user_by_id(user_id: Any) -> dict[str, Any] | None:
    """Return one persisted user by integer primary key, or None."""
    try:
        key = int(user_id)
    except (TypeError, ValueError):
        return None
    row = get_db().execute("SELECT * FROM users WHERE id = ?", (key,)).fetchone()
    return _merge_user_row(row) if row else None


def get_user_by_firebase_uid(firebase_uid: str) -> dict[str, Any] | None:
    """Return one persisted user by Firebase UID, or None."""
    uid = str(firebase_uid or "").strip()
    if not uid:
        return None
    row = get_db().execute(
        "SELECT * FROM users WHERE firebase_uid = ?", (uid,)
    ).fetchone()
    return _merge_user_row(row) if row else None


def get_user_by_email(email: str) -> dict[str, Any] | None:
    """Return one persisted user by case-insensitive email, or None."""
    normalized = _normalize_user_email(email)
    if not normalized:
        return None
    row = get_db().execute(
        "SELECT * FROM users WHERE email = ? COLLATE NOCASE", (normalized,)
    ).fetchone()
    return _merge_user_row(row) if row else None


_USER_UPDATE_FIELDS = {
    "firebase_uid",
    "email",
    "name",
    "picture",
    "avatar_filename",
    "default_template_id",
    "low_confidence_threshold",
    "retention_days",
    "is_admin",
}
_CREDENTIAL_UPDATE_FIELDS = {
    "password_hash",
    "email_verified_at",
    "pending_email",
    "auth_version",
}


def update_user(user_id: int, **fields: Any) -> dict[str, Any] | None:
    """Update mutable profile and credential fields for one user."""
    key = int(user_id)
    updates = {k: v for k, v in fields.items() if k in _USER_UPDATE_FIELDS}
    credential_updates = {
        k: v for k, v in fields.items() if k in _CREDENTIAL_UPDATE_FIELDS
    }
    if not updates and not credential_updates:
        return get_user_by_id(key)
    db = get_db()
    now = _now()
    if updates:
        updates["updated_at"] = now
        assignments = ", ".join(f"{name} = ?" for name in updates)
        db.execute(
            f"UPDATE users SET {assignments} WHERE id = ?",
            (*updates.values(), key),
        )
    if credential_updates:
        existing = db.execute(
            "SELECT user_id FROM local_credentials WHERE user_id = ?", (key,)
        ).fetchone()
        if existing is None and "password_hash" in credential_updates:
            db.execute(
                """
                INSERT INTO local_credentials (
                    user_id, password_hash, email_verified_at, pending_email,
                    auth_version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    key,
                    credential_updates.get("password_hash") or "",
                    credential_updates.get("email_verified_at"),
                    credential_updates.get("pending_email"),
                    int(credential_updates.get("auth_version") or 1),
                    now,
                    now,
                ),
            )
        elif existing is not None:
            assignments = ", ".join(
                f"{name} = ?" for name in credential_updates
            )
            db.execute(
                f"UPDATE local_credentials SET {assignments}, updated_at = ? "
                "WHERE user_id = ?",
                (*credential_updates.values(), now, key),
            )
    db.commit()
    return get_user_by_id(key)


def count_users() -> int:
    """Return the total number of accounts."""
    return int(get_db().execute("SELECT COUNT(*) FROM users").fetchone()[0])


def create_local_user(
    email: str,
    name: str = "",
    *,
    password_hash: str,
    is_admin: bool | None = None,
    email_verified: bool = False,
) -> dict[str, Any]:
    """Create a local email/password account alongside Firebase users."""
    normalized_email = _normalize_user_email(email)
    if not normalized_email:
        raise ValueError("email is required")
    db = get_db()
    now = _now()
    if is_admin is None:
        is_admin = count_users() == 0
    clean_name = " ".join(str(name or "").split()).strip()
    if not clean_name:
        clean_name = normalized_email.split("@", 1)[0]
    clean_name = clean_name[:100]
    firebase_uid = f"local:{uuid.uuid4().hex}"
    try:
        cursor = db.execute(
            """
            INSERT INTO users (
                firebase_uid, email, name, picture, is_admin,
                created_at, updated_at
            ) VALUES (?, ?, ?, '', ?, ?, ?)
            """,
            (
                firebase_uid,
                normalized_email,
                clean_name,
                1 if is_admin else 0,
                now,
                now,
            ),
        )
        user_id = int(cursor.lastrowid)
        db.execute(
            """
            INSERT INTO local_credentials (
                user_id, password_hash, email_verified_at, pending_email,
                auth_version, created_at, updated_at
            ) VALUES (?, ?, ?, NULL, 1, ?, ?)
            """,
            (user_id, password_hash, now if email_verified else None, now, now),
        )
        db.commit()
    except Exception:
        db.rollback()
        raise
    user = get_user_by_id(user_id)
    if user is None:  # pragma: no cover - defensive
        raise RuntimeError("user was not created")
    return user


def bump_auth_version(user_id: int) -> int | None:
    """Increment a local account's auth version and return the new value."""
    key = int(user_id)
    db = get_db()
    now = _now()
    db.execute(
        "UPDATE local_credentials SET auth_version = auth_version + 1, "
        "updated_at = ? WHERE user_id = ?",
        (now, key),
    )
    db.execute("UPDATE users SET updated_at = ? WHERE id = ?", (now, key))
    db.commit()
    row = db.execute(
        "SELECT auth_version FROM local_credentials WHERE user_id = ?", (key,)
    ).fetchone()
    return int(row["auth_version"]) if row else None


def delete_local_user_rows(user_id: int) -> None:
    """Remove local-auth secrets and token rows for a user (caller commits)."""
    key = int(user_id)
    db = get_db()
    db.execute("DELETE FROM local_credentials WHERE user_id = ?", (key,))
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (key,))


def get_or_create_user(
    *,
    firebase_uid: str,
    email: str,
    name: str = "",
    picture: str = "",
) -> dict[str, Any]:
    """Create or refresh a user keyed by Firebase UID without duplicates.

    Verified Google emails are unique across accounts: if the email already
    exists under an older UID, that same row is linked to the current UID
    instead of inserting a second account.
    """
    uid = str(firebase_uid or "").strip()
    normalized_email = _normalize_user_email(email)
    clean_name = str(name or "").strip()
    clean_picture = str(picture or "").strip()
    if not uid:
        raise ValueError("firebase_uid is required")
    if not normalized_email:
        raise ValueError("email is required")

    db = get_db()
    now = _now()
    for attempt in range(2):
        row = db.execute(
            "SELECT * FROM users WHERE firebase_uid = ?", (uid,)
        ).fetchone()
        if row is None:
            row = db.execute(
                "SELECT * FROM users WHERE email = ? COLLATE NOCASE",
                (normalized_email,),
            ).fetchone()
        try:
            if row is not None:
                keep_name = clean_name or str(row["name"] or "")
                keep_picture = clean_picture or str(row["picture"] or "")
                user_id = row["id"]
                db.execute(
                    """
                    UPDATE users
                    SET firebase_uid = ?, email = ?, name = ?, picture = ?,
                        updated_at = ?, last_login_at = ?
                    WHERE id = ?
                    """,
                    (
                        uid,
                        normalized_email,
                        keep_name,
                        keep_picture,
                        now,
                        now,
                        user_id,
                    ),
                )
            else:
                cursor = db.execute(
                    """
                    INSERT INTO users (
                        firebase_uid, email, name, picture, created_at,
                        updated_at, last_login_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        uid,
                        normalized_email,
                        clean_name,
                        clean_picture,
                        now,
                        now,
                        now,
                    ),
                )
                user_id = cursor.lastrowid
            db.commit()
            created = db.execute(
                "SELECT * FROM users WHERE id = ?", (user_id,)
            ).fetchone()
            if created is None:  # pragma: no cover - defensive
                raise RuntimeError("user was not created")
            return _merge_user_row(created) or dict(created)
        except sqlite3.IntegrityError:
            db.rollback()
            if attempt == 1:
                raise
    raise RuntimeError("user could not be persisted")  # pragma: no cover
