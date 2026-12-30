"""Profile helpers: safe avatar storage and account deletion."""

from __future__ import annotations

import os
import re
import time
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from db import get_db
from services.cleanup import delete_job_files
from services.storage import UnsafePathError, safe_join

MIN_LOW_CONFIDENCE = 0.50
MAX_LOW_CONFIDENCE = 0.95
AVATAR_SIZE = 512
_AVATAR_FILENAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}\.png$")
_ALLOWED_FORMATS = {"PNG", "JPEG", "WEBP"}


class AvatarError(ValueError):
    """Raised when an uploaded avatar cannot be accepted."""


def avatars_dir(data_dir: str | Path) -> Path:
    path = Path(data_dir) / "avatars"
    path.mkdir(parents=True, exist_ok=True)
    return path


def avatar_file(data_dir: str | Path, filename: str | None) -> Path | None:
    if not filename or not _AVATAR_FILENAME_RE.fullmatch(str(filename)):
        return None
    try:
        return safe_join(avatars_dir(data_dir), str(filename))
    except UnsafePathError:
        return None


def save_avatar(
    data_dir: str | Path,
    user_id: int,
    upload: Any,
    *,
    max_kb: int = 2048,
) -> str:
    """Validate, re-encode and store an avatar; return the generated name."""
    if upload is None:
        raise AvatarError("Choose an image file.")
    raw = upload.stream.read(int(max_kb) * 1024 + 1)
    if not raw:
        raise AvatarError("The image file is empty.")
    if len(raw) > int(max_kb) * 1024:
        limit = (
            f"{max(1, int(max_kb) // 1024)} MB"
            if int(max_kb) >= 1024
            else f"{int(max_kb)} KB"
        )
        raise AvatarError(f"Avatar must be {limit} or smaller.")
    try:
        with Image.open(BytesIO(raw)) as probe:
            image_format = (probe.format or "").upper()
            if image_format not in _ALLOWED_FORMATS:
                raise AvatarError("Upload a PNG, JPG or WebP image.")
            probe.verify()
        with Image.open(BytesIO(raw)) as image:
            image.load()
            image = image.convert("RGBA" if image.mode in {"RGBA", "LA", "P"} else "RGB")
            image.thumbnail((AVATAR_SIZE, AVATAR_SIZE))
            target = safe_join(avatars_dir(data_dir), f"{user_id}.png")
            temporary = target.with_suffix(".png.tmp")
            # Saving a fresh PNG strips EXIF and other metadata from the upload.
            image.save(temporary, format="PNG", optimize=True)
    except AvatarError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise AvatarError("The file is not a valid image.") from exc
    # On Windows a response may still be streaming the previous avatar for a
    # moment; retry the replacement briefly before giving up cleanly.
    for attempt in range(5):
        try:
            os.replace(temporary, target)
            break
        except PermissionError as exc:
            if attempt == 4:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass
                raise AvatarError("Could not save the image. Try again.") from exc
            time.sleep(0.05)
    return target.name


def remove_avatar(data_dir: str | Path, filename: str | None) -> None:
    path = avatar_file(data_dir, filename)
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _job_artifact_count(data_dir: Path, job_id: str) -> int:
    count = 0
    for folder in ("uploads", "pages"):
        directory = data_dir / folder / job_id
        if directory.is_dir():
            count += sum(1 for item in directory.iterdir() if item.is_file())
    for folder in ("results", "exports"):
        base = data_dir / folder
        if base.is_dir():
            count += sum(
                1
                for pattern in (f"{job_id}.*", f"batch_{job_id}.*")
                for item in base.glob(pattern)
                if item.is_file()
            )
    return count


def deletion_summary(user_id: int) -> dict[str, Any]:
    db = get_db()
    user = db.execute(
        "SELECT email, avatar_filename FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if user is None:
        return {
            "exists": False,
            "jobs": 0,
            "templates": 0,
            "files": 0,
            "exports": 0,
            "verified_records": 0,
            "avatar": False,
        }
    from flask import current_app

    data_dir = Path(current_app.config["DATA_DIR"])
    job_ids = [
        row["id"]
        for row in db.execute(
            "SELECT id FROM jobs WHERE user_id = ?", (user_id,)
        ).fetchall()
    ]
    files = sum(_job_artifact_count(data_dir, str(job_id)) for job_id in job_ids)
    exports = 0
    export_dir = data_dir / "exports"
    if export_dir.is_dir():
        for job_id in job_ids:
            exports += sum(
                1
                for pattern in (f"{job_id}.xlsx", f"batch_{job_id}.xlsx")
                for item in export_dir.glob(pattern)
                if item.is_file()
            )
    return {
        "exists": True,
        "jobs": len(job_ids),
        "templates": int(
            db.execute(
                "SELECT COUNT(*) FROM templates WHERE user_id = ?", (user_id,)
            ).fetchone()[0]
        ),
        "files": files,
        "exports": exports,
        "verified_records": int(
            db.execute(
                "SELECT COUNT(*) FROM verified_records WHERE user_id = ?",
                (user_id,),
            ).fetchone()[0]
        ),
        "avatar": bool(user["avatar_filename"]),
    }


def delete_account_data(user_id: int, data_dir: str | Path) -> dict[str, int]:
    """Delete a user's rows and files. Jobs must already be stopped."""
    data_dir = Path(data_dir)
    db = get_db()
    user = db.execute(
        "SELECT email, avatar_filename FROM users WHERE id = ?", (user_id,)
    ).fetchone()
    if user is None:
        return {"jobs": 0, "templates": 0, "files": 0, "verified_records": 0}
    job_ids = [
        str(row["id"])
        for row in db.execute(
            "SELECT id FROM jobs WHERE user_id = ?", (user_id,)
        ).fetchall()
    ]
    template_count = int(
        db.execute(
            "SELECT COUNT(*) FROM templates WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
    )
    record_count = int(
        db.execute(
            "SELECT COUNT(*) FROM verified_records WHERE user_id = ?", (user_id,)
        ).fetchone()[0]
    )
    files_removed = 0
    for job_id in job_ids:
        files_removed += delete_job_files(job_id, data_dir)
        # Batch exports use a batch_ prefix and are not covered by the glob.
        batch_export = data_dir / "exports" / f"batch_{job_id}.xlsx"
        if batch_export.is_file():
            try:
                batch_export.unlink()
                files_removed += 1
            except OSError:
                pass

    db.execute("DELETE FROM jobs WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM templates WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM verified_records WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM local_credentials WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM email_tokens WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM login_failures WHERE email = ?", (user["email"],))
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))
    db.commit()

    avatar = avatar_file(data_dir, user["avatar_filename"])
    if avatar is not None:
        try:
            avatar.unlink(missing_ok=True)
        except OSError:
            pass
    # Remove any stray avatar variants for this account.
    for item in avatars_dir(data_dir).glob(f"{user_id}.*"):
        if item.is_file():
            try:
                item.unlink()
            except OSError:
                pass
    return {
        "jobs": len(job_ids),
        "templates": template_count,
        "files": files_removed,
        "verified_records": record_count,
    }
