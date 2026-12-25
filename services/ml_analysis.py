"""Read and write the optional analysis sidecar next to a job result."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import ValidationError

from ml.schemas import DocumentAnalysis
from services.storage import UnsafePathError, safe_join


def analysis_file(data_dir: str | Path, job_id: str) -> Path | None:
    """Return the safe path for a job's analysis JSON sidecar, or None for invalid IDs."""
    try:
        path = safe_join(
            Path(data_dir) / "results",
            f"{job_id}.analysis.json",
        )
    except UnsafePathError:
        return None
    return path


def load_analysis(
    data_dir: str | Path,
    job_id: str,
) -> DocumentAnalysis | None:
    """Load and validate a job's analysis sidecar JSON, returning None if absent or invalid."""
    path = analysis_file(data_dir, job_id)
    if path is None or not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return DocumentAnalysis.model_validate(payload)
    except (OSError, ValueError, ValidationError):
        return None


def write_analysis(
    data_dir: str | Path,
    job_id: str,
    analysis: DocumentAnalysis,
) -> Path:
    """Atomically write a validated DocumentAnalysis sidecar file for a job."""
    path = analysis_file(data_dir, job_id)
    if path is None:
        raise UnsafePathError("invalid job id for analysis storage")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(analysis.model_dump(mode="json"), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    temporary.replace(path)
    return path
