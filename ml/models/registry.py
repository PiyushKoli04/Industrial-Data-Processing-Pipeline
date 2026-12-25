"""Process-wide model registry.

Models are loaded once per process, never per request. The registry also keeps
the label configuration so checkpoint label maps are validated the same way in
the FastAPI service and in tests.
"""

from __future__ import annotations

import logging
import threading

from ..config import MLSettings, load_ml_settings
from ..taxonomy import LabelConfig, load_label_config
from .base import PageClassifier
from .transformers_models import BertClassifier, LayoutLmv3Classifier

logger = logging.getLogger(__name__)


class ModelRegistry:
    def __init__(self, settings: MLSettings | None = None) -> None:
        """Create lazy LayoutLMv3 and BERT classifiers from ML settings."""
        self.settings = settings or load_ml_settings()
        self.label_config: LabelConfig = load_label_config(
            self.settings.labels_path
        )
        self.layoutlmv3 = LayoutLmv3Classifier(
            checkpoint=self.settings.layoutlmv3_checkpoint,
            base_model=self.settings.layoutlmv3_base,
            label_config=self.label_config,
            device=self.settings.device,
            max_tokens=self.settings.max_tokens,
        )
        self.bert = BertClassifier(
            checkpoint=self.settings.bert_checkpoint,
            base_model=self.settings.bert_base,
            label_config=self.label_config,
            device=self.settings.device,
            max_tokens=self.settings.max_tokens,
        )
        self._warmup_lock = threading.Lock()

    def classifiers(self) -> tuple[PageClassifier, PageClassifier]:
        """Return the registered LayoutLMv3 and BERT classifiers."""
        return self.layoutlmv3, self.bert

    def status(self) -> dict[str, str]:
        """Return the current availability status of each registered classifier."""
        return {
            "layoutlmv3": self.layoutlmv3.status,
            "bert": self.bert.status,
        }

    def warmup(self) -> None:
        """Load configured checkpoints once at service startup.

        A failed warmup is logged but does not stop the service: the analyzer
        reports the model as unavailable and keeps the rules fallback working.
        """

        with self._warmup_lock:
            for classifier in self.classifiers():
                if not getattr(classifier, "checkpoint", ""):
                    continue
                try:
                    classifier.load()  # type: ignore[attr-defined]
                except Exception as exc:  # noqa: BLE001 - startup is best effort
                    logger.error(
                        "Warmup failed for %s (%s).",
                        classifier.name,
                        type(exc).__name__,
                    )


_registry: ModelRegistry | None = None
_registry_lock = threading.Lock()


def get_registry(settings: MLSettings | None = None) -> ModelRegistry:
    """Return the process-wide model registry, creating it on first use."""
    global _registry
    if _registry is None:
        with _registry_lock:
            if _registry is None:
                _registry = ModelRegistry(settings)
    return _registry


def reset_registry() -> None:
    """Test helper: drop the cached registry."""
    global _registry
    with _registry_lock:
        _registry = None
