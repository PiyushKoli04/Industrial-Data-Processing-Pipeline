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

from db import get_or_create_user
from services import firebase_auth as firebase_auth_service

bp = Blueprint("auth", __name__)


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
        or parsed.path.startswith("/auth/")
        or parsed.path == "/logout"
    ):
        return default
    suffix = parsed.path
    if parsed.query:
        suffix += f"?{parsed.query}"
    if parsed.fragment:
        suffix += f"#{parsed.fragment}"
    return suffix or default


@bp.get("/login")
def login():
    """Render the Google Sign-In page for Firebase-authenticated deployments."""
    if not firebase_auth_service.is_firebase_enabled(current_app.config):
        return redirect(url_for("pages.home"))
    next_url = safe_next_url(request.args.get("next"))
    if getattr(g, "user", None) is not None:
        return redirect(next_url)
    return render_template(
        "login.html",
        next_url=next_url,
        firebase_web_config=firebase_auth_service.firebase_web_config(
            current_app.config
        ),
    )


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

    session.clear()
    session.permanent = True
    session["user_id"] = user["id"]
    session["firebase_uid"] = user["firebase_uid"]
    session["csrf_token"] = secrets.token_urlsafe(32)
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
        if firebase_auth_service.is_firebase_enabled(current_app.config)
        else url_for("pages.home")
    )
    return redirect(target, code=303)
