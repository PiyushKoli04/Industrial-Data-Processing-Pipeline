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


def load_settings() -> Settings:
    return Settings()
