"""Authentication routes: Google sign-in, email/password login and recovery."""

from __future__ import annotations

import secrets
from urllib.parse import urlsplit

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from db import claim_legacy_data, count_legacy_data, get_or_create_user
from extensions import limiter
from services import accounts
from services import firebase_auth as firebase_auth_service
from services.mail import absolute_url, send_email
from services.passwords import (
    hash_password,
    password_needs_rehash,
    validate_password,
    verify_dummy_password,
    verify_password,
)

bp = Blueprint("auth", __name__)

_DELETED_NOTICE = "Your account and its documents have been deleted."
_RESET_NOTICE = "Password updated. Sign in with your new password."
_LOGGED_OUT_NOTICE = "You have been signed out."


def safe_next_url(value: str | None) -> str:
    """Return a safe same-origin redirect path after authentication."""
    default = url_for("pages.home")
    raw = str(value or "").strip()
    if not raw or not raw.startswith("/") or raw.startswith("//") or "\\" in raw:
        return default
    if any(char in raw for char in ("\r", "\n", "\t")):
        return default
    parsed = urlsplit(raw)
    if parsed.scheme or parsed.netloc:
        return default
    if (
        parsed.path.startswith("/login")
        or parsed.path.startswith("/signup")
        or parsed.path.startswith("/auth/")
        or parsed.path.startswith("/forgot-password")
        or parsed.path.startswith("/reset-password")
        or parsed.path == "/logout"
    ):
        return default
    suffix = parsed.path
    if parsed.query:
        suffix += f"?{parsed.query}"
    if parsed.fragment:
        suffix += f"#{parsed.fragment}"
    return suffix or default


def _local_auth_enabled() -> bool:
    value = current_app.config.get("LOCAL_AUTH_ENABLED", False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def _auth_enabled() -> bool:
    return firebase_auth_service.is_firebase_enabled(
        current_app.config
    ) or _local_auth_enabled()


def _form_value(name: str) -> str:
    return (request.form.get(name) or "").strip()


def _login_key() -> str:
    return "login:" + accounts.normalize_email(request.form.get("email"))


def _forgot_key() -> str:
    return "forgot:" + accounts.normalize_email(request.form.get("email"))


def _start_session(user: dict) -> None:
    """Start an authenticated session for a Firebase or local account."""
    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    firebase_uid = str(user.get("firebase_uid") or "")
    if firebase_uid and not firebase_uid.startswith(("local:", "legacy:")):
        session["firebase_uid"] = firebase_uid
    session["auth_version"] = int(user.get("auth_version") or 1)
    session["csrf_token"] = secrets.token_urlsafe(32)


def _firebase_browser_config() -> dict[str, str]:
    if not firebase_auth_service.is_firebase_enabled(current_app.config):
        return {}
    try:
        return firebase_auth_service.firebase_web_config(current_app.config)
    except firebase_auth_service.FirebaseConfigError:
        return {}


def _login_context(
    next_url: str,
    *,
    email: str = "",
    error: str | None = None,
    notice: str | None = None,
) -> dict:
    return {
        "next_url": next_url,
        "email": email,
        "error": error,
        "notice": notice,
        "firebase_enabled": firebase_auth_service.is_firebase_enabled(
            current_app.config
        ),
        "firebase_web_config": _firebase_browser_config(),
    }


def _render_login(
    next_url: str,
    *,
    email: str = "",
    error: str | None = None,
    notice: str | None = None,
    status: int = 200,
):
    return (
        render_template(
            "login.html",
            **_login_context(next_url, email=email, error=error, notice=notice),
        ),
        status,
    )


def _send_password_reset(user: dict) -> None:
    minutes = max(1, int(current_app.config.get("RESET_TOKEN_MINUTES") or 60))
    token = accounts.create_email_token(user["id"], "reset", minutes)
    link = absolute_url("auth.reset_password", token=token)
    send_email(
        user["email"],
        "Reset your password",
        "Open this link to choose a new password "
        f"(expires in {minutes} minutes):\n\n{link}\n",
    )


def _lockout_settings() -> dict[str, int]:
    return {
        "threshold": max(1, int(current_app.config.get("LOCKOUT_THRESHOLD") or 5)),
        "window_minutes": max(
            1, int(current_app.config.get("LOCKOUT_WINDOW_MINUTES") or 15)
        ),
        "lock_minutes": max(1, int(current_app.config.get("LOCKOUT_MINUTES") or 15)),
    }


def _signup_context(
    next_url: str,
    *,
    values: dict | None = None,
    errors: dict | None = None,
) -> dict:
    return {
        "next_url": next_url,
        "first_account": accounts.count_users() == 0,
        "claim_enabled": bool(current_app.config.get("CLAIM_LEGACY_DATA")),
        "legacy_counts": count_legacy_data(),
        "values": values or {},
        "errors": errors or {},
    }


@bp.get("/login")
def login():
    """Render the sign-in page for Google and email/password accounts."""
    if not _auth_enabled():
        return redirect(url_for("pages.home"))
    next_url = safe_next_url(request.args.get("next"))
    if getattr(g, "user", None) is not None:
        return redirect(next_url)
    notice = None
    if request.args.get("deleted"):
        notice = _DELETED_NOTICE
    elif request.args.get("reset"):
        notice = _RESET_NOTICE
    elif request.args.get("logged_out"):
        notice = _LOGGED_OUT_NOTICE
    return render_template(
        "login.html", **_login_context(next_url, notice=notice)
    )


@bp.post("/auth/login")
@limiter.limit("10 per minute", methods=["POST"])
@limiter.limit("5 per 15 minutes", methods=["POST"], key_func=_login_key)
def email_login():
    """Authenticate an email/password account and start a session."""
    if not _auth_enabled():
        return redirect(url_for("pages.home"))
    next_url = safe_next_url(request.values.get("next"))
    if getattr(g, "user", None) is not None:
        return redirect(next_url)

    email = accounts.normalize_email(_form_value("email"))
    password = request.form.get("password") or ""
    settings = _lockout_settings()

    remaining = accounts.lockout_remaining_seconds(email, **settings)
    if remaining > 0:
        minutes = max(1, (remaining + 59) // 60)
        message = (
            f"Too many attempts. Try again in {minutes} minute"
            f"{'s' if minutes != 1 else ''}."
        )
        return _render_login(next_url, email=email, error=message, status=429)

    user = accounts.get_user_by_email(email) if email else None
    valid = False
    if user is not None and user.get("password_hash"):
        valid = verify_password(user["password_hash"], password)
    else:
        verify_dummy_password(password)

    if not valid:
        if email:
            accounts.record_login_failure(email, request.remote_addr or "", **settings)
        return _render_login(
            next_url,
            email=email,
            error="Incorrect email or password.",
            status=401,
        )

    accounts.clear_login_failures(email)
    if password_needs_rehash(user["password_hash"]):
        user = (
            accounts.update_user(
                user["id"], password_hash=hash_password(password)
            )
            or user
        )
    _start_session(user)
    return redirect(next_url, code=303)


@bp.post("/auth/firebase")
def firebase_login():
    """Verify a Firebase ID token, persist the user, and start a session."""
    if not firebase_auth_service.is_firebase_enabled(current_app.config):
        return jsonify({"error": "Firebase Authentication is not enabled."}), 404
    payload = request.get_json(silent=True)
    if isinstance(payload, dict):
        id_token = payload.get("idToken") or payload.get("id_token")
        next_value = payload.get("next")
    else:
        id_token = request.form.get("idToken") or request.form.get("id_token")
        next_value = request.form.get("next")
    if not isinstance(id_token, str) or not id_token.strip():
        return jsonify({"error": "Missing Google sign-in token."}), 400
    try:
        profile = firebase_auth_service.verify_firebase_id_token(id_token)
    except firebase_auth_service.FirebaseAuthError as exc:
        return jsonify({"error": str(exc)}), 401
    except firebase_auth_service.FirebaseConfigError:
        current_app.logger.exception("Firebase Authentication is misconfigured.")
        return jsonify({"error": "Google sign-in is temporarily unavailable."}), 503
    if not firebase_auth_service.is_email_allowed(
        profile.get("email", ""), current_app.config
    ):
        return jsonify(
            {"error": "This Google account is not authorized to sign in."}
        ), 403
    try:
        user = get_or_create_user(**profile)
    except ValueError:
        return jsonify(
            {"error": "Google sign-in did not include the required profile details."}
        ), 401

    _start_session(user)
    redirect_target = safe_next_url(next_value)
    wants_json = (
        request.is_json
        or request.accept_mimetypes.best == "application/json"
    )
    if not wants_json:
        return redirect(redirect_target, code=303)
    return jsonify(
        {
            "ok": True,
            "redirect": redirect_target,
            "user": {
                "id": user["id"],
                "name": user["name"],
                "email": user["email"],
                "picture": user["picture"],
            },
        }
    )


@bp.route("/signup", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
def signup():
    """Create a local email/password account and sign the user in."""
    if not _auth_enabled():
        return redirect(url_for("pages.home"))
    if getattr(g, "user", None) is not None:
        return redirect(url_for("pages.home"))
    next_url = safe_next_url(request.values.get("next"))
    if request.method == "GET":
        return render_template(
            "signup.html", **_signup_context(next_url)
        )

    email = accounts.normalize_email(_form_value("email"))
    name = accounts.clean_name(_form_value("name"))
    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password")
    errors: dict[str, str] = {}
    if not accounts.validate_email(email):
        errors["email"] = "Enter a valid email address."
    if not name:
        errors["name"] = "Enter your name."
    policy_error = validate_password(password, email=email, name=name)
    if policy_error:
        errors["password"] = policy_error
    if confirm != password:
        errors["confirm_password"] = "Passwords do not match."

    if not errors and accounts.get_user_by_email(email) is not None:
        errors["email"] = "An account with this email already exists. Sign in instead."

    if errors:
        return (
            render_template(
                "signup.html",
                **_signup_context(
                    next_url,
                    values={"email": email, "name": name},
                    errors=errors,
                ),
            ),
            400,
        )

    try:
        user = accounts.create_user(
            email,
            name,
            hash_password(password),
            email_verified=False,
        )
    except Exception:  # noqa: BLE001 - likely a unique race
        errors["email"] = "An account with this email already exists. Sign in instead."
        return (
            render_template(
                "signup.html",
                **_signup_context(
                    next_url,
                    values={"email": email, "name": name},
                    errors=errors,
                ),
            ),
            400,
        )

    if bool(current_app.config.get("CLAIM_LEGACY_DATA")):
        claim_legacy_data(user["id"])
    _start_session(user)
    return redirect(next_url, code=303)


@bp.route("/forgot-password", methods=["GET", "POST"])
@limiter.limit("5 per hour", methods=["POST"])
@limiter.limit("3 per hour", methods=["POST"], key_func=_forgot_key)
def forgot_password():
    """Send a single-use password reset link if a local account matches."""
    if not _auth_enabled():
        return redirect(url_for("pages.home"))
    if request.method == "GET":
        return render_template(
            "forgot_password.html", submitted=False, email=""
        )

    email = accounts.normalize_email(_form_value("email"))
    if accounts.validate_email(email):
        user = accounts.get_user_by_email(email)
        if user is not None and user.get("password_hash"):
            try:
                _send_password_reset(user)
            except Exception:  # noqa: BLE001 - never reveal delivery failures
                current_app.logger.warning(
                    "Password reset email could not be queued."
                )
    # Always show the same response so account existence is not revealed.
    return render_template("forgot_password.html", submitted=True, email=email)


@bp.route("/reset-password", methods=["GET", "POST"])
@limiter.limit("10 per hour", methods=["POST"])
def reset_password():
    """Consume a reset token and set a new local password."""
    if not _auth_enabled():
        return redirect(url_for("pages.home"))
    token = (
        request.form.get("token")
        if request.method == "POST"
        else request.args.get("token")
    ) or ""
    token = token.strip()

    def _invalid():
        return (
            render_template(
                "reset_password.html",
                token="",
                error="This reset link is invalid or has expired.",
                errors={},
                invalid=True,
            ),
            400,
        )

    if request.method == "GET":
        if not token or accounts.peek_email_token(token, "reset") is None:
            return _invalid()
        return render_template(
            "reset_password.html",
            token=token,
            error=None,
            errors={},
            invalid=False,
        )

    record = accounts.peek_email_token(token, "reset")
    if record is None:
        return _invalid()
    user = accounts.get_user_by_id(record["user_id"])
    if user is None or not user.get("password_hash"):
        return _invalid()

    password = request.form.get("password") or ""
    confirm = request.form.get("confirm_password")
    errors: dict[str, str] = {}
    policy_error = validate_password(
        password, email=user.get("email"), name=user.get("name")
    )
    if policy_error:
        errors["password"] = policy_error
    if confirm != password:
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
    if consumed is None:
        return _invalid()
    new_version = int(user.get("auth_version") or 1) + 1
    accounts.update_user(
        user["id"],
        password_hash=hash_password(password),
        auth_version=new_version,
    )
    accounts.clear_login_failures(user["email"])
    return redirect(url_for("auth.login", reset=1), code=303)


@bp.post("/logout")
@bp.post("/auth/logout")
def logout():
    """Clear the signed-in session and return to the login page."""
    session.clear()
    wants_json = (
        request.is_json
        or request.accept_mimetypes.best == "application/json"
    )
    if wants_json:
        return jsonify({"ok": True})
    target = (
        url_for("auth.login")
        if _auth_enabled()
        else url_for("pages.home")
    )
    return redirect(target, code=303)
