"""Profile screen: preferences, avatar and account deletion."""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    g,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)

from db import get_db, get_user_by_id, update_user
from extensions import limiter
from services import accounts
from services.passwords import (
    hash_password,
    validate_password,
    verify_password,
)
from services.profile import (
    AvatarError,
    MAX_LOW_CONFIDENCE,
    MIN_LOW_CONFIDENCE,
    avatar_file,
    delete_account_data,
    deletion_summary,
    remove_avatar,
    save_avatar,
)
from services.runner import cancel_or_wait_jobs
from services.templates_store import get_saved_template, list_saved_templates

bp = Blueprint("profile", __name__)

_MAX_NAME_LENGTH = 100

_NOTICE_MAP = {
    "saved": "Profile updated.",
    "password_changed": "Password changed. Other sessions have been signed out.",
    "avatar_saved": "Profile photo updated.",
    "avatar_removed": "Profile photo removed.",
}


def _clean_name(name: object) -> str:
    cleaned = " ".join(str(name or "").split()).strip()
    if not cleaned:
        return ""
    return cleaned[:_MAX_NAME_LENGTH]


def _row() -> dict:
    user = getattr(g, "user", None)
    user_id = user["id"] if user is not None else session.get("user_id")
    row = get_user_by_id(user_id) if user_id is not None else None
    if row is None:
        abort(404)
    return row


def _context(row: dict, **extra) -> dict:
    data_dir = str(current_app.config["DATA_DIR"])
    threshold = row.get("low_confidence_threshold")
    default_threshold = float(current_app.config["LOW_CONFIDENCE_THRESHOLD"])
    notice = None
    for key, message in _NOTICE_MAP.items():
        if request.args.get(key):
            notice = message
            break
    context = {
        "user": row,
        "templates": list_saved_templates(user_id=row["id"]),
        "deletion": deletion_summary(row["id"]),
        "avatar_url": (
            url_for("profile.avatar") if row.get("avatar_filename") else None
        ),
        "threshold_value": threshold if threshold is not None else default_threshold,
        "threshold_using_default": threshold is None,
        "default_threshold_pct": round(default_threshold * 100),
        "threshold_min_pct": round(MIN_LOW_CONFIDENCE * 100),
        "threshold_max_pct": round(MAX_LOW_CONFIDENCE * 100),
        "retention_hours": current_app.config["RETENTION_HOURS"],
        "max_retention_days": current_app.config["MAX_USER_RETENTION_DAYS"],
        "avatar_max_kb": current_app.config["AVATAR_MAX_KB"],
        "notice": notice,
        "form_errors": {},
        "form": "profile",
        "data_dir": data_dir,
    }
    context.update(extra)
    return context


@bp.get("/profile")
def profile_page():
    """Render the signed-in user's profile and preferences form."""
    if getattr(g, "user", None) is None:
        # Firebase is disabled in local anonymous mode, where there is no
        # account or profile to show.
        return redirect(url_for("pages.home"))
    row = _row()
    return render_template("profile.html", **_context(row))


@bp.get("/profile/avatar")
def avatar():
    """Serve the signed-in user's stored avatar image."""
    row = _row()
    path = avatar_file(current_app.config["DATA_DIR"], row.get("avatar_filename"))
    if path is None or not path.is_file():
        abort(404)
    response = send_file(path, mimetype="image/png", conditional=False, max_age=0)
    response.headers["Cache-Control"] = "private, no-store"
    return response


def _fail(row: dict, form: str, errors: dict[str, str], status: int = 400):
    return (
        render_template(
            "profile.html",
            **_context(row, form_errors=errors, form=form),
        ),
        status,
    )


@bp.post("/profile/update")
def update_profile():
    """Validate and save the signed-in user's profile preferences."""
    row = _row()
    errors: dict[str, str] = {}
    name = _clean_name(request.form.get("name"))
    if not name:
        errors["name"] = "Enter your name."

    template_id = (request.form.get("default_template_id") or "").strip() or None
    if template_id is not None and get_saved_template(
        template_id, user_id=row["id"]
    ) is None:
        errors["default_template_id"] = "Choose one of your saved templates."

    raw_threshold = (request.form.get("low_confidence_threshold") or "").strip()
    threshold_value: float | None = None
    if raw_threshold:
        try:
            parsed = float(raw_threshold)
        except ValueError:
            errors["low_confidence_threshold"] = "Enter a number between 0.50 and 0.95."
        else:
            if not (MIN_LOW_CONFIDENCE <= parsed <= MAX_LOW_CONFIDENCE):
                errors["low_confidence_threshold"] = (
                    f"Choose a threshold between {MIN_LOW_CONFIDENCE:.2f} "
                    f"and {MAX_LOW_CONFIDENCE:.2f}."
                )
            else:
                threshold_value = round(parsed, 4)

    max_days = int(current_app.config.get("MAX_USER_RETENTION_DAYS") or 90)
    raw_retention = (request.form.get("retention_days") or "").strip()
    retention_value: int | None = None
    if raw_retention:
        try:
            retention_value = int(raw_retention)
        except ValueError:
            errors["retention_days"] = "Enter a whole number of days."
        else:
            if retention_value == 0:
                retention_value = None
            elif retention_value < 1 or retention_value > max_days:
                errors["retention_days"] = (
                    f"Choose between 1 and {max_days} days, or leave blank "
                    "to use the default."
                )

    if errors:
        return _fail(row, "profile", errors, 400)

    update_user(
        row["id"],
        name=name,
        default_template_id=template_id,
        low_confidence_threshold=threshold_value,
        retention_days=retention_value,
    )
    return redirect(url_for("profile.profile_page", saved=1))


@bp.post("/profile/avatar")
def upload_avatar():
    """Validate, re-encode and save the signed-in user's avatar."""
    row = _row()
    upload = request.files.get("avatar")
    try:
        filename = save_avatar(
            current_app.config["DATA_DIR"],
            row["id"],
            upload,
            max_kb=int(current_app.config.get("AVATAR_MAX_KB") or 2048),
        )
    except AvatarError as exc:
        return _fail(row, "avatar", {"avatar": str(exc)}, 400)
    old = row.get("avatar_filename")
    if old and old != filename:
        remove_avatar(current_app.config["DATA_DIR"], old)
    update_user(row["id"], avatar_filename=filename)
    return redirect(url_for("profile.profile_page", avatar_saved=1))


@bp.post("/profile/password")
@limiter.limit("10 per hour", methods=["POST"])
def change_password():
    """Change the password for a local email/password account."""
    row = _row()
    if not row.get("has_local_password"):
        return _fail(
            row,
            "password",
            {
                "password": (
                    "This account signs in with Google. Change your password "
                    "in your Google Account."
                )
            },
            400,
        )

    current_password = request.form.get("current_password") or ""
    new_password = request.form.get("new_password") or ""
    confirm_password = request.form.get("confirm_password")
    errors: dict[str, str] = {}
    if not verify_password(row.get("password_hash") or "", current_password):
        errors["current_password"] = "Current password is incorrect."
    policy_error = validate_password(
        new_password, email=row.get("email"), name=row.get("name")
    )
    if policy_error:
        errors["new_password"] = policy_error
    if confirm_password != new_password:
        errors["confirm_password"] = "Passwords do not match."
    if (
        not policy_error
        and "current_password" not in errors
        and verify_password(row.get("password_hash") or "", new_password)
    ):
        errors["new_password"] = "Choose a password different from your current one."
    if errors:
        return _fail(row, "password", errors, 400)

    new_version = int(row.get("auth_version") or 1) + 1
    accounts.update_user(
        row["id"],
        password_hash=hash_password(new_password),
        auth_version=new_version,
    )
    accounts.clear_login_failures(row["email"])
    # Keep this session signed in while invalidating other sessions.
    session["auth_version"] = new_version
    return redirect(url_for("profile.profile_page", password_changed=1))


@bp.post("/profile/avatar/delete")
def delete_avatar():
    """Remove the signed-in user's stored avatar image."""
    row = _row()
    remove_avatar(current_app.config["DATA_DIR"], row.get("avatar_filename"))
    update_user(row["id"], avatar_filename=None)
    return redirect(url_for("profile.profile_page", avatar_removed=1))


@bp.post("/profile/delete")
def delete_account():
    """Cancel running jobs and permanently delete the signed-in account."""
    row = _row()
    errors: dict[str, str] = {}

    job_rows = get_db().execute(
        "SELECT id FROM jobs WHERE user_id = ?", (row["id"],)
    ).fetchall()
    job_ids = [str(item["id"]) for item in job_rows]
    wait_seconds = float(
        current_app.config.get("ACCOUNT_DELETE_WAIT_SECONDS") or 0
    )
    still_running = cancel_or_wait_jobs(job_ids, timeout=wait_seconds)
    if still_running:
        errors["delete"] = (
            "A document is still processing. Wait for it to finish, then try again."
        )
        return _fail(row, "delete", errors, 409)

    delete_account_data(row["id"], current_app.config["DATA_DIR"])
    session.clear()
    return redirect(url_for("auth.login", deleted=1))
