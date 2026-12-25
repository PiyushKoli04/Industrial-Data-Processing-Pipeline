from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from schemas import DocumentResult
from services.storage import UnsafePathError, safe_join


def result_file(data_dir: str | Path, job: dict[str, Any]) -> Path | None:
    """Return the path to a job's result JSON file if it exists safely."""
    result_path = job.get("result_path")
    if not result_path:
        return None
    try:
        path = safe_join(Path(data_dir), str(result_path))
    except UnsafePathError:
        return None
    return path if path.is_file() else None


def load_result(data_dir: str | Path, job: dict[str, Any]) -> DocumentResult | None:
    """Load and validate a job's stored DocumentResult, or return None."""
    path = result_file(data_dir, job)
    if path is None:
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return DocumentResult.model_validate(payload)
    except (OSError, ValueError, ValidationError):
        return None


def write_result(data_dir: str | Path, job: dict[str, Any], result: DocumentResult) -> Path:
    """Atomically write a job's DocumentResult JSON to disk."""
    result_path = job.get("result_path")
    if not result_path:
        raise ValueError("job has no result path")
    path = safe_join(Path(data_dir), str(result_path))
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(result.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
    return path
