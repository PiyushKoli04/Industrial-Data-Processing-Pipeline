from __future__ import annotations

import logging
import os
import re
import secrets
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import urlsplit

import click
from flask import (
    Flask,
    abort,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import LoginManager, current_user, login_user, logout_user

from config import load_settings
from db import claim_legacy_data, close_db, init_db
from extensions import limiter
from routes import api_bp, auth_bp, pages_bp, profile_bp
from services import accounts
from services.auth import User, load_user as load_user_from_id, safe_next_url
from services.formatting import confidence_label, format_created, status_meta
from services.mail import dev_links_enabled
from services.passwords import hash_password
from services.processing_mode import current_processing_mode, remote_configuration
from services.storage import ensure_data_dirs

APP_VERSION = "0.6.0"

_TOKEN_QUERY_RE = re.compile(r"([?&](?:token|code|next_token)=)[^&\s\"']+")
_TOKEN_PATH_RE = re.compile(r"(/(?:reset-password|verify-email)/)[A-Za-z0-9_\-]+")


class _TokenRedactingFilter(logging.Filter):
    """Remove one-time tokens from log records (access logs included)."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001
            return True
        redacted = _TOKEN_QUERY_RE.sub(r"\1[redacted]", message)
        redacted = _TOKEN_PATH_RE.sub(r"\1[redacted]", redacted)
        if redacted != message:
            record.msg = redacted
            record.args = ()
        return True


def _install_token_log_filter() -> None:
    handler = logging.StreamHandler()
    handler.addFilter(_TokenRedactingFilter())
    for name in ("werkzeug", __name__):
        logger = logging.getLogger(name)
        if not any(isinstance(f, _TokenRedactingFilter) for f in logger.filters):
            logger.addFilter(_TokenRedactingFilter())


def _host_is_local(host: str) -> bool:
    hostname = (urlsplit(f"//{host or ''}").hostname or "").lower()
    return hostname in {"localhost", "127.0.0.1", "::1"}


def create_app(test_config: dict | None = None) -> Flask:
    settings = load_settings()
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=settings.secret_key,
        SITE_PASSWORD=settings.site_password,
        APP_NAME=settings.app_name,
        DISPLAY_NAME=settings.display_name,
        APP_VERSION=APP_VERSION,
        DATA_DIR=str(settings.data_dir),
        MAX_UPLOAD_MB=settings.max_upload_mb,
        RETENTION_HOURS=settings.retention_hours,
        CLEANUP_INTERVAL_MINUTES=settings.cleanup_interval_minutes,
        OCR_BACKEND=settings.ocr_backend,
        OCR_FAST_CONFIDENCE=settings.ocr_fast_confidence,
        OCR_DPI=settings.ocr_dpi,
        OCR_LANGUAGE=settings.ocr_language,
        OCR_TIMEOUT=settings.ocr_timeout,
        MAX_PAGES=settings.max_pages,
        LOW_CONFIDENCE_THRESHOLD=settings.low_confidence_threshold,
        CLASSIFICATION_CONFIDENCE_THRESHOLD=(
            settings.classification_confidence_threshold
        ),
        AUTO_APPROVE_THRESHOLD=settings.auto_approve_threshold,
        CLASSIFIER_MODEL_PATH=settings.classifier_model_path,
        TESSERACT_CMD=settings.tesseract_cmd,
        SCHEMA_SUGGESTER=settings.schema_suggester,
        SCHEMA_SUGGESTION_INCLUDE_TEXT=settings.schema_suggestion_include_text,
        LOCAL_LLM_BASE_URL=settings.local_llm_base_url,
        LOCAL_LLM_MODEL=settings.local_llm_model,
        LOCAL_LLM_API_KEY=settings.local_llm_api_key,
        LOCAL_LLM_TIMEOUT=settings.local_llm_timeout,
        HOSTED_LLM_ENABLED=settings.hosted_llm_enabled,
        HOSTED_LLM_BASE_URL=settings.hosted_llm_base_url,
        HOSTED_LLM_MODEL=settings.hosted_llm_model,
        HOSTED_LLM_API_KEY=settings.hosted_llm_api_key,
        HOSTED_LLM_TIMEOUT=settings.hosted_llm_timeout,
        APP_MODE=settings.app_mode,
        REMOTE_SERVICE_URL=settings.remote_service_url,
        REMOTE_SERVICE_TOKEN=settings.remote_service_token,
        REMOTE_TIMEOUT=settings.remote_timeout,
        REMOTE_CONNECT_TIMEOUT=settings.remote_connect_timeout,
        REMOTE_HEALTH_TIMEOUT=settings.remote_health_timeout,
        REMOTE_MAX_UPLOAD_MB=settings.remote_max_upload_mb,
        REMOTE_RETENTION_HOURS=settings.remote_retention_hours,
        REMOTE_VERIFY_TLS=settings.remote_verify_tls,
        ML_ENABLED=settings.ml_enabled,
        ML_SERVICE_URL=settings.ml_service_url,
        ML_SERVICE_TOKEN=settings.ml_service_token,
        ML_TIMEOUT=settings.ml_timeout,
        ML_VERIFIED_RECORDS=settings.ml_verified_records,
        CLAIM_LEGACY_DATA=settings.claim_legacy_data,
        SITE_URL=settings.site_url,
        SESSION_LIFETIME_HOURS=settings.session_lifetime_hours,
        REMEMBER_DAYS=settings.remember_days,
        RESET_TOKEN_MINUTES=settings.reset_token_minutes,
        VERIFY_TOKEN_MINUTES=settings.verify_token_minutes,
        REQUIRE_EMAIL_VERIFICATION=settings.require_email_verification,
        DEV_EMAIL_LINKS=settings.dev_email_links,
        SMTP_HOST=settings.smtp_host,
        SMTP_PORT=settings.smtp_port,
        SMTP_USERNAME=settings.smtp_username,
        SMTP_PASSWORD=settings.smtp_password,
        SMTP_FROM=settings.smtp_from,
        SMTP_USE_TLS=settings.smtp_use_tls,
        SMTP_USE_SSL=settings.smtp_use_ssl,
        LOCKOUT_THRESHOLD=settings.lockout_threshold,
        LOCKOUT_WINDOW_MINUTES=settings.lockout_window_minutes,
        LOCKOUT_MINUTES=settings.lockout_minutes,
        RATELIMIT_STORAGE_URI=settings.rate_limit_storage_uri,
        MAX_USER_RETENTION_DAYS=settings.max_user_retention_days,
        AVATAR_MAX_KB=settings.avatar_max_kb,
        ACCOUNT_DELETE_WAIT_SECONDS=settings.account_delete_wait_seconds,
        IS_RENDER=bool(os.environ.get("RENDER")),
    )
    if test_config:
        app.config.update(test_config)

    if app.config.get("IS_RENDER"):
        # Console link printing is never allowed on a deployed host.
        app.config["DEV_EMAIL_LINKS"] = False
        app.config["SESSION_COOKIE_SECURE"] = True

    app.config["MAX_CONTENT_LENGTH"] = int(app.config["MAX_UPLOAD_MB"]) * 1024 * 1024
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.config["DATA_DIR"] = str(Path(app.config["DATA_DIR"]).resolve())
    app.config["PATHS"] = ensure_data_dirs(Path(app.config["DATA_DIR"]))

    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["REMEMBER_COOKIE_HTTPONLY"] = True
    app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
        hours=max(1, int(app.config.get("SESSION_LIFETIME_HOURS") or 12))
    )
    app.config["REMEMBER_COOKIE_DURATION"] = timedelta(
        days=max(1, int(app.config.get("REMEMBER_DAYS") or 30))
    )
    app.config["SESSION_COOKIE_SECURE"] = False
    app.config["REMEMBER_COOKIE_SECURE"] = False

    _install_token_log_filter()

    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()

    login_manager = LoginManager()
    login_manager.init_app(app)
    login_manager.login_view = "auth.login"
    login_manager.login_message = None
    login_manager.session_protection = "strong"

    @login_manager.user_loader
    def _load_user(user_id: str) -> User | None:
        return load_user_from_id(user_id)

    @login_manager.unauthorized_handler
    def _unauthorized():
        if request.path.startswith("/api/"):
            return jsonify({"error": "Authentication required."}), 401
        next_target = ""
        if request.method == "GET" and request.full_path:
            next_target = request.full_path.rstrip("?")
        target = safe_next_url(next_target)
        if accounts.count_users() == 0:
            return redirect(url_for("auth.signup", next=target) if target else url_for("auth.signup"))
        return redirect(url_for("auth.login", next=target) if target else url_for("auth.login"))

    app.config["RATELIMIT_STORAGE_URI"] = str(
        app.config.get("RATELIMIT_STORAGE_URI") or "memory://"
    )
    if app.config.get("TESTING") and not app.config.get("RATELIMIT_TESTING"):
        app.config["RATELIMIT_ENABLED"] = False
    else:
        app.config.setdefault("RATELIMIT_ENABLED", True)
    limiter.init_app(app)

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(profile_bp)

    _AUTH_EXEMPT_ENDPOINTS = {
        "static",
        "healthz",
        "auth.login",
        "auth.signup",
        "auth.forgot_password",
        "auth.reset_password",
        "auth.verify_email",
    }

    site_password = str(app.config.get("SITE_PASSWORD") or "").strip()

    if os.environ.get("RENDER") and not site_password:
        # Fail closed instead of exposing document uploads on a public host.
        raise RuntimeError(
            "SITE_PASSWORD must be set before deploying on Render. Add it in "
            "the Render dashboard and redeploy."
        )

    if site_password:

        @app.before_request
        def require_site_password():
            # Render's health check must answer without credentials.
            if request.path == "/healthz":
                return None
            auth = request.authorization
            if (
                auth is not None
                and auth.type == "basic"
                and secrets.compare_digest(auth.username or "", "docu")
                and secrets.compare_digest(auth.password or "", site_password)
            ):
                return None
            return (
                "Authentication required.",
                401,
                {"WWW-Authenticate": 'Basic realm="DocuSheet", charset="UTF-8"'},
            )

    @app.before_request
    def configure_session_cookies():
        # Secure cookies everywhere except plain localhost development.
        secure = bool(app.config.get("IS_RENDER")) or not _host_is_local(
            request.host
        )
        app.config["SESSION_COOKIE_SECURE"] = secure
        app.config["REMEMBER_COOKIE_SECURE"] = secure
        return None

    @app.before_request
    def csrf_protect():
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return None
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if (
            not expected
            or not supplied
            or not secrets.compare_digest(str(expected), str(supplied))
        ):
            if request.path.startswith("/api/"):
                return jsonify({"error": "Invalid or missing CSRF token."}), 403
            abort(403)
        return None

    @app.before_request
    def authenticate_request():
        endpoint = request.endpoint or ""
        if current_user.is_authenticated:
            stored_version = session.get("auth_version")
            if stored_version is None:
                session["auth_version"] = current_user.auth_version
            elif int(stored_version) != int(current_user.auth_version):
                # Password/email changed or account deleted elsewhere.
                logout_user()
                csrf = session.get("csrf_token")
                session.clear()
                if csrf:
                    session["csrf_token"] = csrf

        if endpoint in _AUTH_EXEMPT_ENDPOINTS:
            return None

        # Test-only compatibility bootstrap: existing MVP tests seed rows
        # without accounts and call routes anonymously. This never runs
        # outside TESTING and stops as soon as a real user exists.
        if (
            app.config.get("TESTING") is True
            and app.config.get("TESTING_LEGACY_AUTH", True)
            and not current_user.is_authenticated
            and accounts.count_users() == 0
        ):
            legacy = accounts.create_user(
                "legacy@localhost",
                app.config["DISPLAY_NAME"],
                hash_password(secrets.token_urlsafe(32)),
                is_admin=True,
                email_verified=True,
            )
            claim_legacy_data(legacy["id"])
            user = User(legacy)
            login_user(user)
            session.permanent = True
            session["auth_version"] = user.auth_version

        if not current_user.is_authenticated:
            return login_manager.unauthorized()
        return None

    @app.after_request
    def security_headers(response):
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'self'; base-uri 'self'; form-action 'self'; "
            "frame-ancestors 'none'; img-src 'self' data:; "
            "font-src 'self'; style-src 'self'; script-src 'self'; connect-src 'self'",
        )
        return response

    def csrf_token() -> str:
        token = session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token
        return token

    app.jinja_env.globals["csrf_token"] = csrf_token
    app.jinja_env.globals["status_meta"] = status_meta
    app.jinja_env.filters["datetime_display"] = format_created
    app.jinja_env.filters["confidence_display"] = confidence_label

    @app.context_processor
    def layout_context() -> dict:
        endpoint = request.endpoint or ""
        active_nav = "home"
        if endpoint.startswith("pages.templates"):
            active_nav = "templates"
        elif endpoint.startswith("pages.stats"):
            active_nav = "stats"
        elif endpoint.startswith("pages.settings"):
            active_nav = "settings"
        elif endpoint.startswith("pages.history"):
            active_nav = "history"
        elif endpoint.startswith("pages.profile") or endpoint.startswith("profile."):
            active_nav = "profile"
        remote = remote_configuration()
        display_name = app.config["DISPLAY_NAME"]
        threshold = float(app.config["LOW_CONFIDENCE_THRESHOLD"])
        avatar_url = None
        if current_user.is_authenticated:
            display_name = current_user.name or display_name
            if current_user.low_confidence_threshold is not None:
                threshold = float(current_user.low_confidence_threshold)
            if current_user.avatar_filename:
                avatar_url = url_for("profile.avatar")
        return {
            "active_nav": active_nav,
            "app_name": app.config["APP_NAME"],
            "display_name": display_name,
            "app_version": app.config["APP_VERSION"],
            "current_user_avatar_url": avatar_url,
            "is_admin": bool(
                getattr(current_user, "is_admin", False)
                if current_user.is_authenticated
                else False
            ),
            "max_upload_mb": app.config["MAX_UPLOAD_MB"],
            "current_year": date.today().year,
            "processing_mode": current_processing_mode(),
            "remote_configured": remote["configured"],
            "remote_host": remote["host"],
            "remote_retention_hours": remote["retention_hours"],
            "remote_max_upload_mb": remote["max_upload_mb"],
            "user_low_confidence_threshold": threshold,
            "require_email_verification": bool(
                app.config.get("REQUIRE_EMAIL_VERIFICATION")
            ),
            "dev_email_links": dev_links_enabled(),
            "is_render": bool(app.config.get("IS_RENDER")),
        }

    @app.get("/healthz")
    def healthz():
        return jsonify({"status": "ok"})

    @app.cli.command("claim-legacy-data")
    @click.option("--email", required=True, help="Account that should own legacy rows.")
    def claim_legacy_data_command(email: str) -> None:
        """One-time import of rows that predate per-user accounts."""
        owner = accounts.get_user_by_email(email)
        if owner is None:
            raise click.ClickException("No account exists with that email.")
        counts = claim_legacy_data(owner["id"])
        click.echo(
            "Claimed {jobs} job(s), {templates} template(s) and "
            "{verified_records} verified record(s).".format(**counts)
        )

    @app.errorhandler(403)
    def forbidden(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Forbidden."}), 403
        return (
            render_template(
                "error.html",
                code=403,
                title="Access denied",
                message="This request could not be verified. Reload the page and try again.",
            ),
            403,
        )

    @app.errorhandler(404)
    def not_found(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Not found."}), 404
        return (
            render_template(
                "error.html",
                code=404,
                title="Page not found",
                message="The page or document you asked for does not exist.",
            ),
            404,
        )

    @app.errorhandler(413)
    def too_large(error):
        limit = app.config["MAX_UPLOAD_MB"]
        if request.path.startswith("/api/"):
            return jsonify({"error": f"File exceeds the {limit} MB limit."}), 413
        return (
            render_template(
                "error.html",
                code=413,
                title="File too large",
                message=f"The upload limit is {limit} MB.",
            ),
            413,
        )

    @app.errorhandler(429)
    def too_many_requests(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "Too many requests. Try again shortly."}), 429
        return (
            render_template(
                "error.html",
                code=429,
                title="Too many attempts",
                message="Please wait a moment before trying again.",
            ),
            429,
        )

    @app.errorhandler(500)
    def server_error(error):
        if request.path.startswith("/api/"):
            return jsonify({"error": "The server could not complete the request."}), 500
        return (
            render_template(
                "error.html",
                code=500,
                title="Something went wrong",
                message="The server hit an unexpected error. The document was not sent anywhere unless connected processing was explicitly enabled for this upload.",
            ),
            500,
        )

    return app


if __name__ == "__main__":
    from services.cleanup import start_cleanup_worker, sweep_expired
    from services.runner import recover_jobs

    app = create_app()
    # Enforce retention before requeueing interrupted jobs so an old job cannot
    # be resurrected after its files were meant to be removed.
    sweep_expired(app)
    start_cleanup_worker(app)
    # Only the server process may pick up and run interrupted jobs. Scripts that
    # call create_app (setup checks, fixtures, tests) must never start a worker.
    recover_jobs(app)
    app.run(
        host="127.0.0.1",
        port=int(os.environ.get("PORT", "5000")),
        debug=False,
    )
