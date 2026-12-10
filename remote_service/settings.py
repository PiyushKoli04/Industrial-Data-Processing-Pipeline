"""Settings for the FastAPI remote processing service.

All settings use the ``REMOTE_`` prefix so the local Flask app and the remote
service can share one ``.env`` during local testing. In production the service
should receive secrets from its own environment, not a checked-in file.
"""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parents[1]


class RemoteSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="REMOTE_",
        env_file=BASE_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    host: str = "127.0.0.1"
    port: int = 8000
    service_token: str = ""
    max_upload_mb: int = 50
    max_pages: int = 100
    retention_hours: float = 0.0
    storage_dir: Path = Path(tempfile.gettempdir()) / "docu-sheet-remote"

    ocr_backend: str = "auto"
    ocr_dpi: int = 300
    ocr_language: str = "eng"
    ocr_timeout: int = 120
    low_confidence_threshold: float = 0.75
    classification_confidence_threshold: float = 0.55
    classifier_model_path: str = ""
    tesseract_cmd: str = ""

    def adapter_config(self) -> dict[str, Any]:
        """Translate remote settings into the local pipeline's config keys."""
        return {
            "MAX_UPLOAD_MB": self.max_upload_mb,
            "MAX_PAGES": self.max_pages,
            "OCR_BACKEND": self.ocr_backend,
            "OCR_DPI": self.ocr_dpi,
            "OCR_LANGUAGE": self.ocr_language,
            "OCR_TIMEOUT": self.ocr_timeout,
            "LOW_CONFIDENCE_THRESHOLD": self.low_confidence_threshold,
            "CLASSIFICATION_CONFIDENCE_THRESHOLD": (
                self.classification_confidence_threshold
            ),
            "CLASSIFIER_MODEL_PATH": self.classifier_model_path,
            "TESSERACT_CMD": self.tesseract_cmd,
        }
