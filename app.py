from __future__ import annotations

import os
import secrets
from datetime import date, timedelta
from pathlib import Path

import click
from flask import (
    Flask,
    abort,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from config import load_settings
from db import claim_legacy_data, close_db, get_user_by_email, get_user_by_id, init_db
from extensions import limiter
from routes import api_bp, auth_bp, pages_bp, profile_bp
from services.firebase_auth import (
    FirebaseConfigError,
    is_firebase_enabled,
    validate_firebase_config,
)
from services.formatting import confidence_label, format_created, status_meta
from services.processing_mode import current_processing_mode, remote_configuration
from services.storage import ensure_data_dirs

APP_VERSION = "0.6.0"


def create_app(test_config: dict | None = None) -> Flask:
    """Create and configure the Flask application instance."""
    settings = load_settings()
    app = Flask(__name__)
    app.config.from_mapping(
        SECRET_KEY=settings.secret_key,
        SITE_PASSWORD=settings.site_password,
        APP_NAME=settings.app_name,
        DISPLAY_NAME=settings.display_name,
        APP_VERSION=APP_VERSION,
        FIREBASE_AUTH_ENABLED=settings.firebase_auth_enabled,
        LOCAL_AUTH_ENABLED=settings.local_auth_enabled,
        FIREBASE_API_KEY=settings.firebase_api_key,
        FIREBASE_AUTH_DOMAIN=settings.firebase_auth_domain,
        FIREBASE_PROJECT_ID=settings.firebase_project_id,
        FIREBASE_APP_ID=settings.firebase_app_id,
        FIREBASE_STORAGE_BUCKET=settings.firebase_storage_bucket,
        FIREBASE_MESSAGING_SENDER_ID=settings.firebase_messaging_sender_id,
        FIREBASE_MEASUREMENT_ID=settings.firebase_measurement_id,
        FIREBASE_SERVICE_ACCOUNT_JSON=settings.firebase_service_account_json,
        FIREBASE_SERVICE_ACCOUNT_FILE=settings.firebase_service_account_file,
        FIREBASE_CLIENT_EMAIL=settings.firebase_client_email,
        FIREBASE_PRIVATE_KEY=settings.firebase_private_key,
        ALLOWED_EMAILS=settings.allowed_emails,
        ALLOWED_EMAIL_DOMAINS=settings.allowed_email_domains,
        DATA_DIR=str(settings.data_dir),
        MAX_UPLOAD_MB=settings.max_upload_mb,
        RETENTION_HOURS=settings.retention_hours,
        MAX_USER_RETENTION_DAYS=settings.max_user_retention_days,
        AVATAR_MAX_KB=settings.avatar_max_kb,
        ACCOUNT_DELETE_WAIT_SECONDS=settings.account_delete_wait_seconds,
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
        RESET_TOKEN_MINUTES=settings.reset_token_minutes,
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
    )
    if test_config:
        app.config.update(test_config)

    app.config["MAX_CONTENT_LENGTH"] = int(app.config["MAX_UPLOAD_MB"]) * 1024 * 1024
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.config["SESSION_COOKIE_HTTPONLY"] = True
    app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
    app.config["PERMANENT_SESSION_LIFETIME"] = timedelta(
        hours=max(1, int(app.config.get("SESSION_LIFETIME_HOURS") or 12))
    )
    app.config["IS_RENDER"] = bool(os.environ.get("RENDER"))
    app.config["DATA_DIR"] = str(Path(app.config["DATA_DIR"]).resolve())
    app.config["PATHS"] = ensure_data_dirs(Path(app.config["DATA_DIR"]))

    if "RATELIMIT_ENABLED" not in (test_config or {}):
        app.config["RATELIMIT_ENABLED"] = not bool(app.config.get("TESTING"))
    limiter.init_app(app)

    # Render terminates TLS at its proxy, so mark the session cookie Secure
    # there. Local HTTP runs (and tests) keep the default.
    if app.config["IS_RENDER"]:
        app.config["SESSION_COOKIE_SECURE"] = True

    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(auth_bp)
    app.register_blueprint(profile_bp)

    site_password = str(app.config.get("SITE_PASSWORD") or "").strip()
    firebase_auth_enabled = is_firebase_enabled(app.config)
    local_auth_setting = app.config.get("LOCAL_AUTH_ENABLED", False)
    if isinstance(local_auth_setting, str):
        local_auth_enabled = local_auth_setting.strip().lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
    else:
        local_auth_enabled = bool(local_auth_setting)
    app_login_enabled = firebase_auth_enabled or local_auth_enabled

    if firebase_auth_enabled:
        try:
            app.config["FIREBASE_WEB_CONFIG"] = validate_firebase_config(
                app.config
            )
        except FirebaseConfigError as exc:
            raise RuntimeError(str(exc)) from exc

    if os.environ.get("RENDER") and (
        not str(app.config.get("SECRET_KEY") or "").strip()
        or str(app.config.get("SECRET_KEY")).strip()
        == "docu-sheet-local-dev-change-me"
    ):
        raise RuntimeError(
            "SECRET_KEY must be set to a strong random value on Render."
        )

    if os.environ.get("RENDER") and not site_password and not app_login_enabled:
        # Fail closed instead of exposing document uploads on a public host.
        raise RuntimeError(
            "SITE_PASSWORD or Firebase Authentication must be configured "
            "before deploying on Render. Add SITE_PASSWORD, enable local "
            "email/password authentication, or set the Firebase environment "
            "variables in the Render dashboard and redeploy."
        )

    if site_password and app_login_enabled:
        app.logger.warning(
            "SITE_PASSWORD is ignored while account sign-in is enabled."
        )

    if site_password and not app_login_enabled:

        @app.before_request
        def require_site_password():
            """Enforce HTTP Basic auth when a site password is configured."""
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

    if app_login_enabled:

        @app.before_request
        def load_user_and_require_login():
            """Restore the signed-in user and protect authenticated routes."""
            g.user = None
            user_id = session.get("user_id")
            if user_id is not None:
                user = get_user_by_id(user_id)
                session_uid = session.get("firebase_uid")
                session_version = session.get("auth_version")
                version_mismatch = False
                if user is not None:
                    try:
                        expected_version = int(session_version or 1)
                        version_mismatch = expected_version != int(
                            user.get("auth_version") or 1
                        )
                    except (TypeError, ValueError):
                        version_mismatch = True
                if (
                    user is None
                    or version_mismatch
                    or (session_uid and user.get("firebase_uid") != session_uid)
                ):
                    session.clear()
                else:
                    g.user = user

            # Health checks and static assets stay public.
            if request.path == "/healthz" or request.path.startswith("/static/"):
                return None
            # The login page and auth endpoints handle their own access rules.
            if request.path in {
                "/login",
                "/signup",
                "/forgot-password",
                "/reset-password",
                "/auth/login",
                "/auth/firebase",
                "/auth/logout",
                "/logout",
            }:
                return None
            if getattr(g, "user", None) is None:
                if request.path.startswith("/api/"):
                    return jsonify({"error": "Authentication required."}), 401
                next_path = request.full_path.rstrip("?")
                return redirect(url_for("auth.login", next=next_path))
            return None

    @app.before_request
    def csrf_protect():
        """Validate the CSRF token on state-changing requests."""
        if request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return None
        expected = session.get("csrf_token")
        supplied = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token")
        if (
            not expected
            or not supplied
            or not secrets.compare_digest(str(expected), str(supplied))
        ):
            if request.path.startswith(("/api/", "/auth/")):
                return jsonify({"error": "Invalid or missing CSRF token."}), 403
            abort(403)
        return None

    @app.after_request
    def security_headers(response):
        """Attach default security headers to every HTTP response."""
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        if firebase_auth_enabled and request.path == "/login":
            csp = (
                "default-src 'self'; base-uri 'self'; form-action 'self'; "
                "frame-ancestors 'none'; "
                "img-src 'self' data: https://lh3.googleusercontent.com "
                "https://*.googleusercontent.com; "
                "font-src 'self'; style-src 'self'; "
                "script-src 'self' https://www.gstatic.com https://apis.google.com; "
                "connect-src 'self' https://identitytoolkit.googleapis.com "
                "https://securetoken.googleapis.com https://www.googleapis.com "
                "https://*.firebaseapp.com; "
                "frame-src https://accounts.google.com "
                "https://*.firebaseapp.com https://*.web.app"
            )
        elif firebase_auth_enabled:
            csp = (
                "default-src 'self'; base-uri 'self'; form-action 'self'; "
                "frame-ancestors 'none'; "
                "img-src 'self' data: https://lh3.googleusercontent.com "
                "https://*.googleusercontent.com; "
                "font-src 'self'; style-src 'self'; script-src 'self'; "
                "connect-src 'self'"
            )
        else:
            csp = (
                "default-src 'self'; base-uri 'self'; form-action 'self'; "
                "frame-ancestors 'none'; img-src 'self' data:; "
                "font-src 'self'; style-src 'self'; script-src 'self'; "
                "connect-src 'self'"
            )
        response.headers.setdefault("Content-Security-Policy", csp)
        return response

    def csrf_token() -> str:
        """Return the current session's CSRF token, creating one if missing."""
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
        """Provide shared navigation, app metadata, and mode details to templates."""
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
        current_user = getattr(g, "user", None)
        avatar_url = (
            url_for("profile.avatar")
            if current_user is not None and current_user.get("avatar_filename")
            else None
        )
        return {
            "active_nav": active_nav,
            "app_name": app.config["APP_NAME"],
            "display_name": app.config["DISPLAY_NAME"],
            "app_version": app.config["APP_VERSION"],
            "firebase_auth_enabled": firebase_auth_enabled,
            "current_user": current_user,
            "current_user_avatar_url": avatar_url,
            "is_admin": bool(
                current_user is None or current_user.get("is_admin")
            ),
            "max_upload_mb": app.config["MAX_UPLOAD_MB"],
            "current_year": date.today().year,
            "processing_mode": current_processing_mode(),
            "remote_configured": remote["configured"],
            "remote_host": remote["host"],
            "remote_retention_hours": remote["retention_hours"],
            "remote_max_upload_mb": remote["max_upload_mb"],
        }

    @app.get("/healthz")
    def healthz():
        """Return a simple unauthenticated liveness probe response."""
        return jsonify({"status": "ok"})

    @app.cli.command("claim-legacy-data")
    @click.option("--email", required=True, help="Account that should own legacy rows.")
    def claim_legacy_data_command(email: str) -> None:
        """One-time import of rows that predate per-user accounts."""
        owner = get_user_by_email(email)
        if owner is None:
            raise click.ClickException("No account exists with that email.")
        counts = claim_legacy_data(owner["id"])
        click.echo(
            "Claimed {jobs} job(s), {templates} template(s) and "
            "{verified_records} verified record(s).".format(**counts)
        )

    @app.errorhandler(403)
    def forbidden(error):
        """Render a JSON or HTML response for HTTP 403 errors."""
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
        """Render a JSON or HTML response for HTTP 404 errors."""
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
        """Render a JSON or HTML response when an upload exceeds the size limit."""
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

    @app.errorhandler(500)
    def server_error(error):
        """Render a JSON or HTML response for unexpected HTTP 500 errors."""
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
