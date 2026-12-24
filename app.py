from __future__ import annotations

import os
import secrets
from datetime import date
from pathlib import Path

from flask import Flask, abort, jsonify, render_template, request, session

from config import load_settings
from db import close_db, init_db
from routes import api_bp, pages_bp
from services.formatting import confidence_label, format_created, status_meta
from services.processing_mode import current_processing_mode, remote_configuration
from services.storage import ensure_data_dirs

APP_VERSION = "0.6.0"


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
    )
    if test_config:
        app.config.update(test_config)

    app.config["MAX_CONTENT_LENGTH"] = int(app.config["MAX_UPLOAD_MB"]) * 1024 * 1024
    app.config["SEND_FILE_MAX_AGE_DEFAULT"] = 0
    app.config["DATA_DIR"] = str(Path(app.config["DATA_DIR"]).resolve())
    app.config["PATHS"] = ensure_data_dirs(Path(app.config["DATA_DIR"]))

    # Render terminates TLS at its proxy, so mark the session cookie Secure
    # there. Local HTTP runs (and tests) keep the default.
    if os.environ.get("RENDER"):
        app.config["SESSION_COOKIE_SECURE"] = True

    app.teardown_appcontext(close_db)
    with app.app_context():
        init_db()

    app.register_blueprint(pages_bp)
    app.register_blueprint(api_bp)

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
        remote = remote_configuration()
        return {
            "active_nav": active_nav,
            "app_name": app.config["APP_NAME"],
            "display_name": app.config["DISPLAY_NAME"],
            "app_version": app.config["APP_VERSION"],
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
        return jsonify({"status": "ok"})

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
