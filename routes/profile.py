"""Profile screen: settings, avatar, password, email and account deletion."""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    redirect,
    render_template,
    request,
    send_file,
    session,
    url_for,
)
from flask_login import current_user, login_required

from db import get_db
from services import accounts
from services.mail import absolute_url, send_email
from services.passwords import hash_password, validate_password, verify_password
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

_NOTICE_MAP = {
    "saved": "Profile updated.",
    "password_changed": "Password changed. Other sessions have been signed out.",
    "avatar_saved": "Profile photo updated.",
    "avatar_removed": "Profile photo removed.",
    "email_pending": "Check your new email address to confirm the change.",
    "verified": "Email address verified.",
    "email_changed": "Email address updated.",
    "verification_sent": "Verification email sent.",
    "email_unverified": "Your email address is not verified yet.",
}


def _row() -> dict:
    row = accounts.get_user_by_id(current_user.id)
    if row is None:  # pragma: no cover - deleted account edge case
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
@login_required
def profile_page():
    row = _row()
    return render_template("profile.html", **_context(row))


@bp.get("/profile/avatar")
@login_required
def avatar():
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
@login_required
def update_profile():
    row = _row()
    errors: dict[str, str] = {}
    name = accounts.clean_name(request.form.get("name"))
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

    accounts.update_user(
        row["id"],
        name=name,
        default_template_id=template_id,
        low_confidence_threshold=threshold_value,
        retention_days=retention_value,
    )
    return redirect(url_for("profile.profile_page", saved=1))


@bp.post("/profile/password")
@login_required
def change_password():
    row = _row()
    current_password = request.form.get("current_password") or ""
    new_password = request.form.get("new_password") or ""
    confirm = request.form.get("confirm_password")
    errors: dict[str, str] = {}
    if not verify_password(row["password_hash"], current_password):
        errors["current_password"] = "Current password is incorrect."
    policy_error = validate_password(
        new_password, email=row["email"], name=row["name"]
    )
    if policy_error:
        errors["new_password"] = policy_error
    if confirm is not None and confirm != new_password:
        errors["confirm_password"] = "Passwords do not match."
    if errors:
        return _fail(row, "password", errors, 400)

    new_version = int(row.get("auth_version") or 1) + 1
    accounts.update_user(
        row["id"],
        password_hash=hash_password(new_password),
        auth_version=new_version,
    )
    session["auth_version"] = new_version
    accounts.clear_login_failures(row["email"])
    return redirect(url_for("profile.profile_page", password_changed=1))


@bp.post("/profile/email")
@login_required
def change_email():
    row = _row()
    current_password = request.form.get("current_password") or ""
    new_email = accounts.normalize_email(request.form.get("new_email"))
    errors: dict[str, str] = {}
    if not verify_password(row["password_hash"], current_password):
        errors["current_password"] = "Current password is incorrect."
    if not accounts.validate_email(new_email):
        errors["new_email"] = "Enter a valid email address."
    elif new_email == row["email"]:
        errors["new_email"] = "That is already your email address."
    else:
        existing = accounts.get_user_by_email(new_email)
        if existing is not None and existing["id"] != row["id"]:
            errors["new_email"] = "That email address cannot be used."
    if errors:
        return _fail(row, "email", errors, 400)

    accounts.update_user(row["id"], pending_email=new_email)
    minutes = int(current_app.config.get("VERIFY_TOKEN_MINUTES") or 1440)
    token = accounts.create_email_token(
        row["id"], "change_email", minutes, new_email=new_email
    )
    link = absolute_url("auth.verify_email", token=token)
    send_email(
        new_email,
        "Confirm your new email address",
        "Open this link to confirm your new email address "
        f"(expires in {minutes} minutes):\n\n{link}\n",
    )
    return redirect(url_for("profile.profile_page", email_pending=1))


@bp.post("/profile/avatar")
@login_required
def upload_avatar():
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
    accounts.update_user(row["id"], avatar_filename=filename)
    return redirect(url_for("profile.profile_page", avatar_saved=1))


@bp.post("/profile/avatar/delete")
@login_required
def delete_avatar():
    row = _row()
    remove_avatar(current_app.config["DATA_DIR"], row.get("avatar_filename"))
    accounts.update_user(row["id"], avatar_filename=None)
    return redirect(url_for("profile.profile_page", avatar_removed=1))


@bp.post("/profile/delete")
@login_required
def delete_account():
    row = _row()
    errors: dict[str, str] = {}
    password = request.form.get("password") or ""
    if not verify_password(row["password_hash"], password):
        errors["password"] = "Password is incorrect."
        return _fail(row, "delete", errors, 400)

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
    from flask_login import logout_user

    logout_user()
    session.clear()
    return redirect(url_for("auth.login", deleted=1))
