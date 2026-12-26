"""Verified field values used as a correction source.

Only values explicitly added through this module are considered verified. The
table is created by ``db.init_db``; this module uses plain SQLite so the ML
service can read it without importing Flask.
"""

from __future__ import annotations

import re
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from ml.errors import VerifiedRecordError
from ml.taxonomy import CANONICAL_LABELS

FIELD_KEY_PATTERN = re.compile(r"^[a-z0-9_]{1,64}$")
RECORD_ID_PATTERN = re.compile(r"^[a-f0-9]{32}$")
MAX_VALUE_LENGTH = 500


class VerifiedRecordDuplicate(VerifiedRecordError):
    """The same document type, field and value already exists."""


@dataclass(frozen=True)
class VerifiedRecord:
    id: str
    document_type: str
    field_key: str
    value: str
    source_job_id: str | None = None
    verified_by: str | None = None
    verified_at: str = ""
    notes: str | None = None
    user_id: int | None = None

    def as_dict(self) -> dict[str, Any]:
        """Serialize the verified record as a dictionary."""
        return {
            "id": self.id,
            "document_type": self.document_type,
            "field_key": self.field_key,
            "value": self.value,
            "source_job_id": self.source_job_id,
            "verified_by": self.verified_by,
            "verified_at": self.verified_at,
            "notes": self.notes,
        }


def _db_path(data_dir_or_path: str | Path) -> Path:
    """Resolve a data directory or file path to the SQLite database file."""
    path = Path(data_dir_or_path)
    if path.suffix.lower() in {".db", ".sqlite", ".sqlite3"}:
        return path
    return path / "app.db"


def _validate_lookup(document_type: str | None, field_key: str | None) -> None:
    """Validate optional document type and field key filter arguments."""
    if document_type is not None and document_type not in CANONICAL_LABELS:
        raise VerifiedRecordError("The document type is not supported.")
    if field_key is not None and not FIELD_KEY_PATTERN.fullmatch(field_key):
        raise VerifiedRecordError("The field key is not valid.")


def _validate_value(
    document_type: str,
    field_key: str,
    value: str,
) -> str:
    """Validate and trim a verified record's key fields and value."""
    if document_type not in CANONICAL_LABELS:
        raise VerifiedRecordError("The document type is not supported.")
    if not FIELD_KEY_PATTERN.fullmatch(field_key):
        raise VerifiedRecordError("The field key is not valid.")
    if not isinstance(value, str) or not value.strip():
        raise VerifiedRecordError("A verified value is required.")
    cleaned = value.strip()
    if len(cleaned) > MAX_VALUE_LENGTH:
        raise VerifiedRecordError("The verified value is too long.")
    return cleaned


def _row_to_record(row: sqlite3.Row) -> VerifiedRecord:
    """Convert a SQLite row into a VerifiedRecord instance."""
    columns = row.keys()
    return VerifiedRecord(
        id=row["id"],
        document_type=row["document_type"],
        field_key=row["field_key"],
        value=row["value"],
        source_job_id=row["source_job_id"],
        verified_by=row["verified_by"],
        verified_at=row["verified_at"],
        notes=row["notes"],
        user_id=row["user_id"] if "user_id" in columns else None,
    )


def list_verified_records(
    data_dir_or_path: str | Path,
    *,
    document_type: str | None = None,
    field_key: str | None = None,
    user_id: int | None = None,
) -> list[VerifiedRecord]:
    """Return verified rows, optionally filtered by owner, type and field."""

    _validate_lookup(document_type, field_key)
    path = _db_path(data_dir_or_path)
    if not path.is_file():
        return []

    clauses: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        clauses.append("user_id = ?")
        params.append(user_id)
    if document_type is not None:
        clauses.append("document_type = ?")
        params.append(document_type)
    if field_key is not None:
        clauses.append("field_key = ?")
        params.append(field_key)
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    query = (
        "SELECT id, user_id, document_type, field_key, value, source_job_id, "
        "verified_by, verified_at, notes FROM verified_records"
        + where
        + " ORDER BY verified_at DESC, id"
    )

    try:
        connection = sqlite3.connect(str(path), timeout=5)
        connection.row_factory = sqlite3.Row
        try:
            rows = connection.execute(query, params).fetchall()
        finally:
            connection.close()
    except sqlite3.OperationalError:
        # The app has not created the table yet, or this database predates it.
        return []
    return [_row_to_record(row) for row in rows]


def create_verified_record(
    data_dir_or_path: str | Path,
    *,
    document_type: str,
    field_key: str,
    value: str,
    source_job_id: str | None = None,
    verified_by: str | None = None,
    notes: str | None = None,
    user_id: int | None = None,
) -> VerifiedRecord:
    """Insert one explicitly verified value."""

    cleaned_value = _validate_value(document_type, field_key, value)
    path = _db_path(data_dir_or_path)
    record_id = uuid.uuid4().hex
    verified_at = datetime.now().isoformat(timespec="seconds")
    cleaned_notes = notes.strip()[:500] if isinstance(notes, str) and notes.strip() else None
    cleaned_job = (
        source_job_id.strip()[:64]
        if isinstance(source_job_id, str) and source_job_id.strip()
        else None
    )
    cleaned_by = verified_by.strip()[:100] if isinstance(verified_by, str) and verified_by.strip() else None

    try:
        connection = sqlite3.connect(str(path), timeout=5)
        try:
            connection.execute(
                """
                INSERT INTO verified_records (
                    id, user_id, document_type, field_key, value, source_job_id,
                    verified_by, verified_at, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record_id,
                    user_id,
                    document_type,
                    field_key,
                    cleaned_value,
                    cleaned_job,
                    cleaned_by,
                    verified_at,
                    cleaned_notes,
                ),
            )
            connection.commit()
        finally:
            connection.close()
    except sqlite3.IntegrityError as exc:
        raise VerifiedRecordDuplicate(
            "That verified value already exists."
        ) from exc
    except sqlite3.OperationalError as exc:
        raise VerifiedRecordError(
            "The verified-records table is not available."
        ) from exc

    return VerifiedRecord(
        id=record_id,
        document_type=document_type,
        field_key=field_key,
        value=cleaned_value,
        source_job_id=cleaned_job,
        verified_by=cleaned_by,
        verified_at=verified_at,
        notes=cleaned_notes,
        user_id=user_id,
    )


def delete_verified_record(
    data_dir_or_path: str | Path,
    record_id: str,
    *,
    user_id: int | None = None,
) -> bool:
    """Delete one verified row. Returns ``False`` when it does not exist."""

    if not RECORD_ID_PATTERN.fullmatch(str(record_id)):
        return False
    path = _db_path(data_dir_or_path)
    if not path.is_file():
        return False
    try:
        connection = sqlite3.connect(str(path), timeout=5)
        try:
            if user_id is None:
                cursor = connection.execute(
                    "DELETE FROM verified_records WHERE id = ?",
                    (record_id,),
                )
            else:
                cursor = connection.execute(
                    "DELETE FROM verified_records WHERE id = ? AND user_id = ?",
                    (record_id, user_id),
                )
            connection.commit()
            return cursor.rowcount > 0
        finally:
            connection.close()
    except sqlite3.OperationalError:
        return False


class DbVerifiedRecordProvider:
    """Correction-source adapter backed by the app database."""

    def __init__(self, data_dir_or_path: str | Path) -> None:
        """Store the path to the SQLite database."""
        self.path = _db_path(data_dir_or_path)

    def find(self, document_type: str, field_key: str) -> list[VerifiedRecord]:
        """Return verified records matching the document type and field key."""
        return list_verified_records(
            self.path,
            document_type=document_type,
            field_key=field_key,
        )
