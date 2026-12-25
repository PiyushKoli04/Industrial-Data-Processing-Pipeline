"""Configuration for the optional ML analysis layer.

All settings use the ``ML_`` environment prefix. The base application does not
need any of them; they are read only when ML analysis is enabled or when the
standalone FastAPI service starts.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[1]


class MLSettings(BaseSettings):
    """ML settings loaded from ``ML_*`` environment variables or ``.env``."""

    model_config = SettingsConfigDict(
        env_prefix="ML_",
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    enabled: bool = False
    device: str = "auto"

    layoutlmv3_checkpoint: str = ""
    bert_checkpoint: str = ""
    layoutlmv3_base: str = "microsoft/layoutlmv3-base"
    bert_base: str = "bert-base-uncased"

    labels_path: Path = BASE_DIR / "ml" / "labels.json"
    field_schema_path: Path = BASE_DIR / "ml" / "field_schemas.json"

    confidence_threshold: float = Field(default=0.70, ge=0.0, le=1.0)
    field_confidence_threshold: float = Field(default=0.75, ge=0.0, le=1.0)
    rules_confidence_threshold: float = Field(default=0.55, ge=0.0, le=1.0)

    classify_max_pages: int = Field(default=5, ge=1)
    max_tokens: int = Field(default=512, ge=16)
    max_concurrency: int = Field(default=1, ge=1)

    verified_records: bool = False
    verified_db_path: Path | None = None

    service_token: str = ""
    max_request_mb: int = Field(default=50, ge=1)
    log_level: str = "INFO"
    host: str = "127.0.0.1"
    port: int = Field(default=8100, ge=1, le=65535)

    @field_validator("labels_path", "field_schema_path", mode="after")
    @classmethod
    def _resolve_bundled_path(cls, value: Path) -> Path:
        """Resolve a relative bundled config path against the project base directory."""
        path = Path(value)
        return path if path.is_absolute() else BASE_DIR / path

    @field_validator("verified_db_path", mode="after")
    @classmethod
    def _resolve_db_path(cls, value: Path | None) -> Path | None:
        """Resolve an optional verified-records database path against the base directory."""
        if value is None:
            return None
        path = Path(value)
        return path if path.is_absolute() else BASE_DIR / path

    @field_validator("device")
    @classmethod
    def _validate_device(cls, value: str) -> str:
        """Normalize and validate the requested inference device name."""
        normalized = value.strip().lower()
        if normalized not in {"auto", "cpu", "cuda"}:
            raise ValueError("device must be one of: auto, cpu, cuda")
        return normalized


def load_ml_settings() -> MLSettings:
    """Load ML settings from environment variables and the .env file."""
    return MLSettings()
