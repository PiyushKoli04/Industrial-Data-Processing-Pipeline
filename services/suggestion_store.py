from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from schemas import SuggestionRecord
from services.storage import JOB_ID_PATTERN, UnsafePathError, safe_join


def suggestion_path(data_dir: str | Path, job_id: str) -> Path:
    """Return the validated path for a job's schema suggestion JSON."""
    if not JOB_ID_PATTERN.fullmatch(job_id or ""):
        raise UnsafePathError("invalid job id")
    return safe_join(Path(data_dir), "results", f"{job_id}.suggestion.json")


def write_suggestion(
    data_dir: str | Path,
    job_id: str,
    record: SuggestionRecord,
) -> Path | None:
    """Atomically persist a job's schema suggestion record to disk."""
    try:
        path = suggestion_path(data_dir, job_id)
    except UnsafePathError:
        return None
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(
            record.model_dump(mode="json", by_alias=True),
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
    temporary.replace(path)
    return path


def load_suggestion(
    data_dir: str | Path,
    job_id: str,
) -> SuggestionRecord | None:
    """Load and validate a job's stored suggestion record, or return None."""
    try:
        path = suggestion_path(data_dir, job_id)
    except UnsafePathError:
        return None
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return SuggestionRecord.model_validate(payload)
    except (OSError, ValueError, ValidationError):
        return None
