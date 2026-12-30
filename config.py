from __future__ import annotations

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent


class Settings(BaseSettings):
    """Application settings loaded from environment / .env."""

    model_config = SettingsConfigDict(
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "DocuSheet"
    display_name: str = "Navin"
    secret_key: str = "docu-sheet-local-dev-change-me"
    site_password: str = ""

    # Firebase Authentication (Google Sign-In). Disabled by default so local
    # desktop/offline use and the existing SITE_PASSWORD gate keep working.
    firebase_auth_enabled: bool = False
    # Enable the app login screen for email/password accounts without
    # Firebase. When Firebase is enabled, email/password login is always
    # available alongside Google sign-in.
    local_auth_enabled: bool = False
    firebase_api_key: str = ""
    firebase_auth_domain: str = ""
    firebase_project_id: str = ""
    firebase_app_id: str = ""
    firebase_storage_bucket: str = ""
    firebase_messaging_sender_id: str = ""
    firebase_measurement_id: str = ""
    firebase_service_account_json: str = ""
    firebase_service_account_file: str = ""
    firebase_client_email: str = ""
    firebase_private_key: str = ""
    allowed_emails: str = ""
    allowed_email_domains: str = ""

    data_dir: Path = BASE_DIR / "data"
    app_mode: str = "offline"
    max_upload_mb: int = 50
    retention_hours: int = 24
    cleanup_interval_minutes: int = 60
    ocr_backend: str = "auto"
    ocr_fast_confidence: float = 0.93
    ocr_dpi: int = 300
    ocr_language: str = "eng"
    ocr_timeout: int = 120
    max_pages: int = 100
    low_confidence_threshold: float = 0.75
    classification_confidence_threshold: float = 0.55
    auto_approve_threshold: float = 0.85
    classifier_model_path: str = ""
    tesseract_cmd: str = ""

    # Phase 4 schema suggestions. Rules stay active and local by default.
    schema_suggester: str = "rules"
    schema_suggestion_include_text: bool = False
    local_llm_base_url: str = "http://127.0.0.1:11434/v1"
    local_llm_model: str = ""
    local_llm_api_key: str = ""
    local_llm_timeout: int = 45
    hosted_llm_enabled: bool = False
    hosted_llm_base_url: str = ""
    hosted_llm_model: str = ""
    hosted_llm_api_key: str = ""
    hosted_llm_timeout: int = 45

    # Phase 5 online mode. The remote adapter is used only when the persisted
    # processing mode is online.
    remote_service_url: str = ""
    remote_service_token: str = ""
    remote_timeout: int = 120
    remote_connect_timeout: int = 5
    remote_health_timeout: int = 5
    remote_max_upload_mb: int = 50
    remote_retention_hours: float = 0.0
    remote_verify_tls: bool = True

    # Optional ML analysis sidecar. Disabled by default so the core OCR and
    # extraction pipeline is unaffected when the ML service is not running.
    ml_enabled: bool = False
    ml_service_url: str = ""
    ml_service_token: str = ""
    ml_timeout: int = 120
    ml_verified_records: bool = False

    # Local email/password authentication, sessions and email delivery.
    claim_legacy_data: bool = False
    site_url: str = ""
    session_lifetime_hours: int = 12
    reset_token_minutes: int = 60
    dev_email_links: bool = True
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    lockout_threshold: int = 5
    lockout_window_minutes: int = 15
    lockout_minutes: int = 15
    rate_limit_storage_uri: str = "memory://"

    # Per-user retention and profile preferences.
    max_user_retention_days: int = 90
    avatar_max_kb: int = 2048
    account_delete_wait_seconds: float = 30.0


def load_settings() -> Settings:
    """Load application settings from environment variables and .env."""
    return Settings()
