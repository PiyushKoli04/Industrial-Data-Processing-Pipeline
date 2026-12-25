"""Outbound email with an offline development fallback.

When ``SMTP_HOST`` is configured, mail is sent over SMTP using environment
settings. Otherwise, in local development mode only (``DEV_EMAIL_LINKS`` and
not on Render), the message body including the one-time link is printed to the
console. Tokens are never written to application logs.
"""

from __future__ import annotations

import smtplib
from email.message import EmailMessage

from flask import current_app


def smtp_configured() -> bool:
    return bool(str(current_app.config.get("SMTP_HOST") or "").strip())


def dev_links_enabled() -> bool:
    return bool(current_app.config.get("DEV_EMAIL_LINKS")) and not bool(
        current_app.config.get("IS_RENDER")
    )


def _send_smtp(to: str, subject: str, body: str) -> bool:
    host = str(current_app.config.get("SMTP_HOST") or "").strip()
    port = int(current_app.config.get("SMTP_PORT") or 587)
    username = str(current_app.config.get("SMTP_USERNAME") or "")
    password = str(current_app.config.get("SMTP_PASSWORD") or "")
    sender = (
        str(current_app.config.get("SMTP_FROM") or "").strip()
        or username
        or "no-reply@localhost"
    )
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to
    message.set_content(body)
    try:
        if bool(current_app.config.get("SMTP_USE_SSL")):
            client = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            client = smtplib.SMTP(host, port, timeout=15)
        with client:
            if not bool(current_app.config.get("SMTP_USE_SSL")) and bool(
                current_app.config.get("SMTP_USE_TLS", True)
            ):
                client.starttls()
            if username:
                client.login(username, password)
            client.send_message(message)
        return True
    except (OSError, smtplib.SMTPException) as exc:
        # Never log recipient addresses, bodies or credentials.
        current_app.logger.warning(
            "Email delivery failed (%s).", type(exc).__name__
        )
        return False


def send_email(to: str, subject: str, body: str) -> bool:
    """Send an email, or print it to the console in local dev mode."""
    if smtp_configured():
        return _send_smtp(to, subject, body)
    if dev_links_enabled():
        # Console-only developer aid; intentionally not sent through logging.
        print(f"\n--- {subject} ({to}) ---\n{body}\n--- end email ---\n", flush=True)
        return True
    current_app.logger.warning(
        "Email was not sent because SMTP is not configured."
    )
    return False


def absolute_url(endpoint: str, **values: object) -> str:
    """Build an external URL using SITE_URL when configured."""
    base = str(current_app.config.get("SITE_URL") or "").strip().rstrip("/")
    from flask import url_for

    path = url_for(endpoint, **values)
    if base:
        return f"{base}{path}"
    return url_for(endpoint, _external=True, **values)
