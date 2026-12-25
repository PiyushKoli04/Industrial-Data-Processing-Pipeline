from __future__ import annotations

import re
from pathlib import Path

from werkzeug.utils import secure_filename

ALLOWED_EXTENSIONS = {"pdf", "jpg", "jpeg", "png", "tif", "tiff"}
MAX_FILE_NAME_LENGTH = 160
JOB_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")


class StorageError(Exception):
    """Base class for storage and upload validation failures."""


class InvalidUploadError(StorageError):
    pass


class UnsafePathError(StorageError):
    pass


def ensure_data_dirs(data_dir: Path) -> dict[str, Path]:
    """Create the private storage tree and return named paths."""
    data_dir = Path(data_dir).resolve()
    named = {
        "data": data_dir,
        "uploads": data_dir / "uploads",
        "pages": data_dir / "pages",
        "results": data_dir / "results",
        "exports": data_dir / "exports",
        "templates": data_dir / "templates",
    }
    for path in named.values():
        path.mkdir(parents=True, exist_ok=True)
    return named


def safe_join(base: Path, *parts: str) -> Path:
    """Join path segments and refuse anything that escapes base."""
    base = Path(base).resolve()
    candidate = base.joinpath(*parts).resolve()
    try:
        candidate.relative_to(base)
    except ValueError as exc:
        raise UnsafePathError("path escapes the allowed storage directory") from exc
    return candidate


def safe_job_dir(base: Path, job_id: str) -> Path:
    """Return a validated per-job directory path inside base."""
    if not JOB_ID_PATTERN.fullmatch(job_id or ""):
        raise UnsafePathError("invalid job id")
    return safe_join(base, job_id)


def sanitize_filename(file_name: str) -> str:
    """Return a safe display name without directory components."""
    original = (file_name or "").strip()
    if not original:
        raise InvalidUploadError("file name is empty")

    base_name = Path(original.replace("\\", "/")).name
    cleaned = secure_filename(base_name)
    if not cleaned:
        raise InvalidUploadError("file name has no usable characters")

    cleaned = cleaned[:MAX_FILE_NAME_LENGTH]
    if "." not in cleaned:
        raise InvalidUploadError("file has no extension")
    return cleaned


def generated_upload_name(extension: str) -> str:
    """Return the on-disk name used inside a per-job upload directory.

    The original file name is kept only in the ``jobs.file_name`` metadata
    column, so no user-supplied text reaches the filesystem path.
    """
    cleaned = str(extension or "").strip().lower().lstrip(".")
    if cleaned not in ALLOWED_EXTENSIONS:
        raise InvalidUploadError("unsupported file type")
    return f"source.{cleaned}"


def validate_upload_metadata(
    file_name: str,
    size_bytes: int,
    max_bytes: int,
) -> tuple[str, str]:
    """Validate a single upload and return (safe_name, extension)."""
    safe_name = sanitize_filename(file_name)
    extension = Path(safe_name).suffix.lower().lstrip(".")

    if extension not in ALLOWED_EXTENSIONS:
        raise InvalidUploadError(
            "unsupported file type; use PDF, JPG, PNG, TIF or TIFF"
        )
    if size_bytes <= 0:
        raise InvalidUploadError("file is empty")
    if size_bytes > max_bytes:
        raise InvalidUploadError("file exceeds the upload size limit")

    return safe_name, extension
