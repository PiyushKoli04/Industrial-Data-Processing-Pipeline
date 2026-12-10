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
    data_dir: Path = BASE_DIR / "data"
    max_upload_mb: int = 50
    retention_hours: int = 24
    ocr_backend: str = "auto"
    ocr_dpi: int = 300
    ocr_language: str = "eng"
    ocr_timeout: int = 120
    max_pages: int = 100
    low_confidence_threshold: float = 0.75
    classification_confidence_threshold: float = 0.55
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


def load_settings() -> Settings:
    return Settings()
