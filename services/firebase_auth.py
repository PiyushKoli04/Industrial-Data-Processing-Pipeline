"""Firebase Authentication helpers for Google Sign-In.

The Firebase Admin SDK is imported lazily so local/offline installs and tests
that do not enable Firebase Authentication never need the dependency or any
credentials. Server credentials are read from environment-backed settings and
are never included in the public web configuration sent to the browser.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from config import BASE_DIR

_LOGGER = logging.getLogger(__name__)
_SERVICE_APPS: dict[str, Any] = {}
_SERVICE_LOCK = threading.Lock()
_MAX_ID_TOKEN_LENGTH = 16384

REQUIRED_WEB_FIELDS = {
    "apiKey": "FIREBASE_API_KEY",
    "authDomain": "FIREBASE_AUTH_DOMAIN",
    "projectId": "FIREBASE_PROJECT_ID",
    "appId": "FIREBASE_APP_ID",
}


class FirebaseConfigError(RuntimeError):
    """Raised when Firebase Authentication is enabled but misconfigured."""


class FirebaseAuthError(Exception):
    """Raised when a Firebase ID token cannot be verified for sign-in."""


def _clean(value: Any) -> str:
    return str(value or "").strip()


def is_firebase_enabled(config: Mapping[str, Any]) -> bool:
    """Return whether Firebase Authentication is enabled in the app config."""
    value = config.get("FIREBASE_AUTH_ENABLED", False)
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


def firebase_web_config(config: Mapping[str, Any]) -> dict[str, str]:
    """Return the public Firebase web configuration, validating required keys."""
    web = {
        "apiKey": _clean(config.get("FIREBASE_API_KEY")),
        "authDomain": _clean(config.get("FIREBASE_AUTH_DOMAIN")),
        "projectId": _clean(config.get("FIREBASE_PROJECT_ID")),
        "storageBucket": _clean(config.get("FIREBASE_STORAGE_BUCKET")),
        "messagingSenderId": _clean(config.get("FIREBASE_MESSAGING_SENDER_ID")),
        "appId": _clean(config.get("FIREBASE_APP_ID")),
        "measurementId": _clean(config.get("FIREBASE_MEASUREMENT_ID")),
    }
    missing = [
        env_name
        for key, env_name in REQUIRED_WEB_FIELDS.items()
        if not web.get(key)
    ]
    if missing:
        raise FirebaseConfigError(
            "Firebase Authentication is enabled but the web configuration is "
            f"incomplete. Set {', '.join(missing)}."
        )
    return {key: value for key, value in web.items() if value}


def _normalize_service_account(
    info: Mapping[str, Any], config: Mapping[str, Any]
) -> dict[str, Any]:
    """Ensure a service-account mapping has the fields the Admin SDK needs."""
    normalized = dict(info)
    project_id = _clean(config.get("FIREBASE_PROJECT_ID")) or _clean(
        normalized.get("project_id")
    )
    if project_id:
        normalized["project_id"] = project_id
    if not _clean(normalized.get("project_id")):
        raise FirebaseConfigError("The Firebase service account is missing project_id.")
    if not _clean(normalized.get("client_email")) or not _clean(
        normalized.get("private_key")
    ):
        raise FirebaseConfigError(
            "The Firebase service account is missing client_email or private_key."
        )
    private_key = str(normalized.get("private_key") or "")
    if "\\n" in private_key and "\n" not in private_key:
        private_key = private_key.replace("\\n", "\n")
    normalized["private_key"] = private_key
    normalized.setdefault("type", "service_account")
    normalized.setdefault("token_uri", "https://oauth2.googleapis.com/token")
    return normalized


def _load_service_account(config: Mapping[str, Any]) -> dict[str, Any] | None:
    """Load service-account credentials, or return None for Google ADC."""
    raw_json = _clean(config.get("FIREBASE_SERVICE_ACCOUNT_JSON"))
    if raw_json:
        try:
            info = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            raise FirebaseConfigError(
                "FIREBASE_SERVICE_ACCOUNT_JSON is not valid JSON."
            ) from exc
        if not isinstance(info, dict):
            raise FirebaseConfigError(
                "FIREBASE_SERVICE_ACCOUNT_JSON must contain a JSON object."
            )
        return _normalize_service_account(info, config)

    file_value = _clean(config.get("FIREBASE_SERVICE_ACCOUNT_FILE"))
    if file_value:
        path = Path(file_value).expanduser()
        if not path.is_absolute():
            path = BASE_DIR / path
        try:
            info = json.loads(path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise FirebaseConfigError(
                "FIREBASE_SERVICE_ACCOUNT_FILE could not be read."
            ) from exc
        except json.JSONDecodeError as exc:
            raise FirebaseConfigError(
                "FIREBASE_SERVICE_ACCOUNT_FILE is not valid JSON."
            ) from exc
        if not isinstance(info, dict):
            raise FirebaseConfigError(
                "FIREBASE_SERVICE_ACCOUNT_FILE must contain a JSON object."
            )
        return _normalize_service_account(info, config)

    client_email = _clean(config.get("FIREBASE_CLIENT_EMAIL"))
    private_key = str(config.get("FIREBASE_PRIVATE_KEY") or "")
    if client_email or private_key:
        if not client_email or not private_key.strip():
            raise FirebaseConfigError(
                "Set both FIREBASE_CLIENT_EMAIL and FIREBASE_PRIVATE_KEY, or "
                "provide FIREBASE_SERVICE_ACCOUNT_JSON / "
                "FIREBASE_SERVICE_ACCOUNT_FILE."
            )
        project_id = _clean(config.get("FIREBASE_PROJECT_ID"))
        if not project_id:
            raise FirebaseConfigError(
                "FIREBASE_PROJECT_ID is required with FIREBASE_CLIENT_EMAIL "
                "and FIREBASE_PRIVATE_KEY."
            )
        info = {
            "type": "service_account",
            "project_id": project_id,
            "private_key": private_key,
            "client_email": client_email,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "auth_provider_x509_cert_url": (
                "https://www.googleapis.com/oauth2/v1/certs"
            ),
        }
        return _normalize_service_account(info, config)

    if _clean(os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")):
        return None
    raise FirebaseConfigError(
        "Firebase Authentication is enabled but no server credentials are "
        "configured. Set FIREBASE_SERVICE_ACCOUNT_JSON, "
        "FIREBASE_SERVICE_ACCOUNT_FILE, FIREBASE_CLIENT_EMAIL with "
        "FIREBASE_PRIVATE_KEY, or GOOGLE_APPLICATION_CREDENTIALS."
    )


def validate_firebase_config(config: Mapping[str, Any]) -> dict[str, str]:
    """Validate web and server config at startup and return the public config."""
    web = firebase_web_config(config)
    _load_service_account(config)
    return web


def _cache_key(
    project_id: str, account: Mapping[str, Any] | None
) -> str:
    payload = {
        "project_id": project_id,
        "account": account,
        "adc": _clean(os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")),
    }
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _lazy_certificate_credential(account: Mapping[str, Any]) -> Any:
    """Return an Admin SDK credential that parses the key only when used."""
    from firebase_admin import credentials

    class _LazyCertificate(credentials.Base):
        def __init__(self, info: Mapping[str, Any]) -> None:
            super().__init__()
            self._info = dict(info)
            self._certificate: Any = None
            self._lock = threading.Lock()

        def _load(self) -> Any:
            with self._lock:
                if self._certificate is None:
                    try:
                        self._certificate = credentials.Certificate(
                            dict(self._info)
                        )
                    except Exception as exc:
                        raise FirebaseConfigError(
                            "Firebase server credentials could not be initialized."
                        ) from exc
                return self._certificate

        @property
        def project_id(self) -> str:
            return _clean(self._info.get("project_id"))

        @property
        def service_account_email(self) -> str:
            return _clean(self._info.get("client_email"))

        @property
        def signer(self) -> Any:
            return self._load().signer

        def get_credential(self) -> Any:
            return self._load().get_credential()

    return _LazyCertificate(account)


def _get_firebase_app(config: Mapping[str, Any]) -> Any:
    """Return a cached Firebase Admin app for the active configuration."""
    account = _load_service_account(config)
    project_id = _clean(config.get("FIREBASE_PROJECT_ID")) or _clean(
        (account or {}).get("project_id")
    )
    key = _cache_key(project_id, account)
    with _SERVICE_LOCK:
        cached = _SERVICE_APPS.get(key)
        if cached is not None:
            return cached
        try:
            import firebase_admin
        except ImportError as exc:  # pragma: no cover - dependency is required
            raise FirebaseConfigError(
                "The firebase-admin package is required when Firebase "
                "Authentication is enabled."
            ) from exc
        try:
            options = {"projectId": project_id} if project_id else None
            app_name = f"docusheet-{key[:16]}"
            if account is None:
                firebase_admin.initialize_app(options=options, name=app_name)
            else:
                firebase_admin.initialize_app(
                    _lazy_certificate_credential(account),
                    options=options,
                    name=app_name,
                )
            app = firebase_admin.get_app(app_name)
        except FirebaseConfigError:
            raise
        except Exception as exc:
            raise FirebaseConfigError(
                "Firebase server credentials could not be initialized."
            ) from exc
        _SERVICE_APPS[key] = app
        return app


def normalize_claims(decoded: Mapping[str, Any]) -> dict[str, str]:
    """Validate decoded Firebase claims and return stored profile fields."""
    if not isinstance(decoded, Mapping):
        raise FirebaseAuthError("Google sign-in could not be verified.")
    firebase_claim = decoded.get("firebase")
    provider = (
        firebase_claim.get("sign_in_provider")
        if isinstance(firebase_claim, Mapping)
        else None
    )
    if provider != "google.com":
        raise FirebaseAuthError("Only Google sign-in is supported.")

    uid = _clean(
        decoded.get("uid")
        or decoded.get("user_id")
        or decoded.get("sub")
    )
    email = _clean(decoded.get("email")).lower()
    if not uid:
        raise FirebaseAuthError("Google sign-in did not include a user ID.")
    if not email or decoded.get("email_verified") is not True:
        raise FirebaseAuthError(
            "Google sign-in did not include a verified email address."
        )
    name = _clean(decoded.get("name"))[:200]
    picture = _clean(decoded.get("picture"))
    if picture and not picture.startswith("https://"):
        picture = ""
    return {
        "firebase_uid": uid,
        "email": email,
        "name": name,
        "picture": picture,
    }


def verify_firebase_id_token(
    id_token: str,
    config: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Verify a Firebase ID token with the Admin SDK and return profile data."""
    from flask import current_app, has_app_context

    if config is None:
        if not has_app_context():
            raise FirebaseConfigError(
                "Firebase configuration is unavailable outside an app context."
            )
        config = current_app.config

    token = str(id_token or "").strip()
    if not token or len(token) > _MAX_ID_TOKEN_LENGTH:
        raise FirebaseAuthError("Missing or invalid Google sign-in token.")

    try:
        from firebase_admin import auth as firebase_auth
    except ImportError as exc:  # pragma: no cover - dependency is required
        raise FirebaseConfigError(
            "The firebase-admin package is required when Firebase "
            "Authentication is enabled."
        ) from exc

    app = _get_firebase_app(config)
    try:
        decoded = firebase_auth.verify_id_token(
            token,
            app=app,
            check_revoked=True,
        )
    except FirebaseConfigError:
        raise
    except Exception as exc:
        _LOGGER.warning(
            "Firebase ID token verification failed: %s",
            type(exc).__name__,
        )
        raise FirebaseAuthError(
            "Google sign-in could not be verified. Please try again."
        ) from exc
    return normalize_claims(decoded)


def is_email_allowed(email: str, config: Mapping[str, Any]) -> bool:
    """Return True when the email passes ALLOWED_EMAILS / ALLOWED_EMAIL_DOMAINS."""
    allowed_emails = {
        item.strip().lower()
        for item in str(config.get("ALLOWED_EMAILS") or "").split(",")
        if item.strip()
    }
    allowed_domains = {
        item.strip().lower().lstrip("@")
        for item in str(config.get("ALLOWED_EMAIL_DOMAINS") or "").split(",")
        if item.strip()
    }
    if not allowed_emails and not allowed_domains:
        return True
    normalized = _clean(email).lower()
    if normalized in allowed_emails:
        return True
    domain = normalized.partition("@")[2]
    return bool(domain and domain in allowed_domains)
