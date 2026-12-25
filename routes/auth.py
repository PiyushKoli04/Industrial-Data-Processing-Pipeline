"""Authentication routes: sign up, log in/out, password reset, email verify."""

from __future__ import annotations

import secrets
import sqlite3
from urllib.parse import urlencode

from flask import (
    Blueprint,
    current_app,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user

from db import claim_legacy_data, count_legacy_data
from extensions import limiter
from services import accounts
from services.auth import User, iso_now, safe_next_url
from services.mail import absolute_url, send_email
from services.passwords import (
    hash_password,
    password_needs_rehash,
    validate_password,
    verify_dummy_password,
    verify_password,
)

bp = Blueprint("auth", __name__)


def _form_value(name: str) -> str:
    return (request.form.get(name) or "").strip()


def _login_redirect(next_target: str = ""):
    target = safe_next_url(next_target)
    return redirect(target or url_for("pages.home"))


def _email_key() -> str:
    return "forgot:" + accounts.normalize_email(request.form.get("email"))


def _login_key() -> str:
    return "login:" + accounts.normalize_email(request.form.get("email"))


def _send_verification(user: dict) -> None:
    minutes = int(current_app.config.get("VERIFY_TOKEN_MINUTES") or 1440)
    target_email = user.get("pending_email") or user["email"]
    purpose = "change_email" if user.get("pending_email") else "verify"
    token = accounts.create_email_token(
        user["id"],
        purpose,
        minutes,
        new_email=user.get("pending_email"),
    )
    link = absolute_url("auth.verify_email", token=token)
    send_email(
        target_email,
        "Verify your email address",
        f"Open this link to verify your email address (expires in {minutes} minutes):\n\n{link}\n",
    )


def _send_password_reset(user: dict) -> None:
    minutes = int(current_app.config.get("RESET_TOKEN_MINUTES") or 60)
    token = accounts.create_email_token(user["id"], "reset", minutes)
    link = absolute_url("auth.reset_password", token=token)
    send_email(
        user["email"],
        "Reset your password",
        f"Open this link to choose a new password (expires in {minutes} minutes):\n\n{link}\n",
    )


def _start_session(user_row: dict, *, remember: bool = False) -> User:
    user = User(user_row)
    login_user(user, remember=bool(remember))
    session.permanent = True
    session["auth_version"] = user.auth_version
    return user


@bp.route("/signup", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def signup():
    if current_user.is_authenticated:
        return redirect(url_for("pages.home"))
    next_target = safe_next_url(
        request.values.get("next") if request.method == "POST" else request.args.get("next")
    )
    first_account = accounts.count_users() == 0
    legacy_counts = count_legacy_data()
    claim_enabled = bool(current_app.config.get("CLAIM_LEGACY_DATA"))
    context = {
        "next": next_target,
        "first_account": first_account,
        "legacy_counts": legacy_counts,
        "claim_enabled": claim_enabled,
        "values": {},
        "errors": {},
    }
    if request.method == "GET":
        return render_template("signup.html", **context)

    email = accounts.normalize_email(_form_value("email"))
    name = accounts.clean_name(_form_value("name"))
    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password")
    remember = bool(request.form.get("remember"))
    errors: dict[str, str] = {}
    if not accounts.validate_email(email):
        errors["email"] = "Enter a valid email address."
    if not name:
        errors["name"] = "Enter your name."
    policy_error = validate_password(password, email=email, name=name)
    if policy_error:
        errors["password"] = policy_error
    if confirm is not None and confirm != password:
        errors["confirm_password"] = "Passwords do not match."

    if not errors and accounts.get_user_by_email(email) is not None:
        errors["email"] = (
            "Could not create an account with these details. "
            "Check the form and try again."
        )

    if errors:
        context.update(
            values={"email": email, "name": name},
            errors=errors,
        )
        return render_template("signup.html", **context), 400

    try:
        user_row = accounts.create_user(
            email,
            name,
            hash_password(password),
            email_verified=False,
        )
    except Exception:  # noqa: BLE001 - likely a unique race
        errors["email"] = (
            "Could not create an account with these details. "
            "Check the form and try again."
        )
        context.update(values={"email": email, "name": name}, errors=errors)
        return render_template("signup.html", **context), 400

    if claim_enabled:
        claim_legacy_data(user_row["id"])

    try:
        _send_verification(user_row)
    except Exception:  # noqa: BLE001 - verification email is best effort
        current_app.logger.warning("Verification email could not be queued.")

    _start_session(user_row, remember=remember)
    return _login_redirect(next_target)


@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
@limiter.limit("5 per 15 minutes", methods=["POST"], key_func=_login_key)
def login():
    if current_user.is_authenticated:
        return redirect(url_for("pages.home"))
    next_target = safe_next_url(
        request.values.get("next") if request.method == "POST" else request.args.get("next")
    )
    context = {
        "next": next_target,
        "email": "",
        "error": None,
        "notice": None,
    }
    if request.method == "GET":
        if request.args.get("reset"):
            context["notice"] = "Password updated. Log in with your new password."
        elif request.args.get("logged_out"):
            context["notice"] = "You have been logged out."
        elif request.args.get("deleted"):
            context["notice"] = "Your account and its documents have been deleted."
        return render_template("login.html", **context)

    email = accounts.normalize_email(_form_value("email"))
    password = request.form.get("password") or ""
    remember = bool(request.form.get("remember"))
    context["email"] = email

    remaining = accounts.lockout_remaining_seconds(
        email,
        threshold=int(current_app.config.get("LOCKOUT_THRESHOLD") or 5),
        window_minutes=int(current_app.config.get("LOCKOUT_WINDOW_MINUTES") or 15),
        lock_minutes=int(current_app.config.get("LOCKOUT_MINUTES") or 15),
    )
    if remaining > 0:
        minutes = max(1, (remaining + 59) // 60)
        context["error"] = (
            f"Too many attempts. Try again in {minutes} minute"
            f"{'s' if minutes != 1 else ''}."
        )
        return render_template("login.html", **context), 429

    user_row = accounts.get_user_by_email(email) if email else None
    valid = False
    if user_row is not None:
        valid = verify_password(user_row["password_hash"], password)
    else:
        verify_dummy_password(password)

    if not valid:
        if email:
            accounts.record_login_failure(
                email,
                request.remote_addr or "",
                threshold=int(current_app.config.get("LOCKOUT_THRESHOLD") or 5),
                window_minutes=int(current_app.config.get("LOCKOUT_WINDOW_MINUTES") or 15),
                lock_minutes=int(current_app.config.get("LOCKOUT_MINUTES") or 15),
            )
        context["error"] = "Incorrect email or password."
        return render_template("login.html", **context), 401

    accounts.clear_login_failures(email)
    if password_needs_rehash(user_row["password_hash"]):
        user_row = accounts.update_user(
            user_row["id"], password_hash=hash_password(password)
        ) or user_row
    _start_session(user_row, remember=remember)
    return _login_redirect(next_target)


@bp.post("/logout")
def logout():
    if current_user.is_authenticated:
        logout_user()
    session.clear()
    return redirect(url_for("auth.login", logged_out=1))


@bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
@limiter.limit("3 per hour", methods=["POST"], key_func=_email_key)
def forgot_password():
    if request.method == "GET":
        return render_template("forgot_password.html", submitted=False, email="")

    email = accounts.normalize_email(_form_value("email"))
    if accounts.validate_email(email):
        user_row = accounts.get_user_by_email(email)
        if user_row is not None:
            try:
                _send_password_reset(user_row)
            except Exception:  # noqa: BLE001 - never reveal failures
                current_app.logger.warning("Password reset email could not be queued.")
    # Always show the same response so account existence is not revealed.
    return render_template("forgot_password.html", submitted=True, email=email)


@bp.route("/reset-password", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def reset_password():
    token = (
        request.form.get("token") if request.method == "POST" else request.args.get("token")
    ) or ""
    token = token.strip()
    if request.method == "GET":
        if not accounts.peek_email_token(token, "reset"):
            return (
                render_template(
                    "reset_password.html",
                    token="",
                    error="This reset link is invalid or has expired.",
                    invalid=True,
                ),
                400,
            )
        return render_template("reset_password.html", token=token, error=None, invalid=False)

    record = accounts.peek_email_token(token, "reset")
    if record is None:
        return (
            render_template(
                "reset_password.html",
                token="",
                error="This reset link is invalid or has expired.",
                invalid=True,
            ),
            400,
        )

    user_row = accounts.get_user_by_id(record["user_id"])
    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password")
    errors: dict[str, str] = {}
    policy_error = validate_password(
        password,
        email=user_row["email"] if user_row else None,
        name=user_row["name"] if user_row else None,
    )
    if policy_error:
        errors["password"] = policy_error
    if confirm is not None and confirm != password:
        errors["confirm_password"] = "Passwords do not match."
    if errors:
        return (
            render_template(
                "reset_password.html",
                token=token,
                error=next(iter(errors.values())),
                errors=errors,
                invalid=False,
            ),
            400,
        )

    consumed = accounts.consume_email_token(token, "reset")
    if consumed is None or user_row is None:
        return (
            render_template(
                "reset_password.html",
                token="",
                error="This reset link is invalid or has expired.",
                invalid=True,
            ),
            400,
        )

    accounts.update_user(
        user_row["id"],
        password_hash=hash_password(password),
        auth_version=int(user_row.get("auth_version") or 1) + 1,
    )
    accounts.clear_login_failures(user_row["email"])
    return redirect(url_for("auth.login", reset=1))


@bp.route("/verify-email", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def verify_email():
    if request.method == "GET":
        token = (request.args.get("token") or "").strip()
        if token:
            valid = accounts.peek_email_token(token, "verify") is not None or (
                accounts.peek_email_token(token, "change_email") is not None
            )
            return render_template(
                "verify_email.html",
                token=token if valid else "",
                valid=valid,
                error=None if valid else "This verification link is invalid or has expired.",
                pending=current_user.is_authenticated and bool(current_user.pending_email),
            )
        if current_user.is_authenticated:
            return render_template(
                "verify_email.html",
                token="",
                valid=False,
                error=None,
                pending=bool(current_user.pending_email),
            )
        return redirect(url_for("auth.login"))

    token = (request.form.get("token") or "").strip()
    purposes = ("verify", "change_email")
    record = None
    purpose = None
    for candidate in purposes:
        record = accounts.peek_email_token(token, candidate)
        if record is not None:
            purpose = candidate
            break
    if record is None or purpose is None:
        return (
            render_template(
                "verify_email.html",
                token="",
                valid=False,
                error="This verification link is invalid or has expired.",
                pending=current_user.is_authenticated and bool(current_user.pending_email),
            ),
            400,
        )

    user_row = accounts.get_user_by_id(record["user_id"])
    consumed = accounts.consume_email_token(token, purpose)
    if consumed is None or user_row is None:
        return (
            render_template(
                "verify_email.html",
                token="",
                valid=False,
                error="This verification link is invalid or has expired.",
                pending=current_user.is_authenticated and bool(current_user.pending_email),
            ),
            400,
        )

    if purpose == "change_email":
        new_email = accounts.normalize_email(consumed.get("new_email"))
        if not accounts.validate_email(new_email):
            return (
                render_template(
                    "verify_email.html",
                    token="",
                    valid=False,
                    error="This verification link is invalid or has expired.",
                    pending=False,
                ),
                400,
            )
        new_version = int(user_row.get("auth_version") or 1) + 1
        try:
            accounts.update_user(
                user_row["id"],
                email=new_email,
                pending_email=None,
                email_verified_at=iso_now(),
                auth_version=new_version,
            )
        except sqlite3.IntegrityError:
            # Another account claimed this address after the change was
            # requested. Leave the current email in place and clear the
            # stale pending address.
            accounts.update_user(user_row["id"], pending_email=None)
            return (
                render_template(
                    "verify_email.html",
                    token="",
                    valid=False,
                    error="That email address cannot be used. Choose a different one.",
                    pending=False,
                ),
                400,
            )
        if current_user.is_authenticated and current_user.id == user_row["id"]:
            session["auth_version"] = new_version
        return redirect(url_for("profile.profile_page", email_changed=1))

    if user_row.get("email_verified_at") is None:
        accounts.update_user(user_row["id"], email_verified_at=iso_now())
    return redirect(url_for("profile.profile_page", verified=1))


@bp.post("/verify-email/resend")
@login_required
@limiter.limit("3 per hour", methods=["POST"])
def resend_verification():
    row = accounts.get_user_by_id(current_user.id)
    if row is not None:
        target = row.get("pending_email") or row["email"]
        if not (row.get("email_verified_at") and not row.get("pending_email")):
            try:
                _send_verification(row)
            except Exception:  # noqa: BLE001 - best effort
                current_app.logger.warning("Verification email could not be queued.")
    query = urlencode({"verification_sent": 1})
    return redirect(f"{url_for('profile.profile_page')}?{query}")
