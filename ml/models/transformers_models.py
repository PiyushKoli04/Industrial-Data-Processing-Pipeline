"""Real LayoutLMv3 and BERT page classifiers.

Heavy imports (``torch``, ``transformers``) happen only inside ``_load`` so the
base Flask application and the ML unit tests never need the optional packages.
Both wrappers require a checkpoint whose ``id2label`` map covers the canonical
taxonomy; a base encoder with ``LABEL_0`` labels is rejected instead of being
presented as a real classifier.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from typing import Any

from schemas import PageResult, Word

from ..errors import (
    LabelMapError,
    ModelInferenceError,
    ModelLoadError,
    ModelNotConfigured,
)
from ..taxonomy import LabelConfig, map_id2label
from .base import ModelPagePrediction

logger = logging.getLogger(__name__)

MAX_TOKEN_WARNING = "The page exceeded the model token limit and was truncated."


def _resolve_device(requested: str) -> Any:
    """Pick the PyTorch device for inference from auto, cpu, or cuda."""
    import torch

    if requested == "cpu":
        return torch.device("cpu")
    if requested == "cuda":
        if not torch.cuda.is_available():
            raise ModelLoadError(
                "CUDA was requested but is not available to PyTorch."
            )
        return torch.device("cuda")
    return torch.device("cuda" if torch.cuda.is_available() else "cpu")


def _normalise_boxes(
    page: PageResult,
    words: Sequence[Word] | None = None,
) -> list[list[int]]:
    """Scale word bounding boxes into LayoutLMv3's 0 to 1000 coordinate space."""
    width = max(1.0, float(page.width))
    height = max(1.0, float(page.height))
    boxes: list[list[int]] = []
    for word in words if words is not None else page.words:
        x0, y0, x1, y1 = word.bbox
        boxes.append(
            [
                max(0, min(1000, round(float(x0) / width * 1000))),
                max(0, min(1000, round(float(y0) / height * 1000))),
                max(0, min(1000, round(float(x1) / width * 1000))),
                max(0, min(1000, round(float(y1) / height * 1000))),
            ]
        )
    return boxes


def _best_label(
    probabilities: list[float],
    labels: dict[int, str],
    model_name: str,
) -> tuple[str, float]:
    """Select the highest-probability label and score from model outputs."""
    if not probabilities:
        raise ModelInferenceError(f"{model_name} returned no class scores.")
    index = max(range(len(probabilities)), key=probabilities.__getitem__)
    label = labels.get(index)
    if label is None:
        raise ModelInferenceError(
            f"{model_name} predicted an index outside its label map."
        )
    return label, float(probabilities[index])


class _TransformerPageClassifier:
    """Shared lazy-loading and locking behaviour for both model wrappers."""

    name = "transformer"
    token_warning = MAX_TOKEN_WARNING

    def __init__(
        self,
        *,
        checkpoint: str,
        base_model: str,
        label_config: LabelConfig,
        device: str = "auto",
        max_tokens: int = 512,
    ) -> None:
        """Configure a lazy-loaded transformer classifier wrapper."""
        self.checkpoint = checkpoint.strip()
        self.base_model = base_model
        self.label_config = label_config
        self.requested_device = device
        self.max_tokens = max_tokens
        self.status = "not_fine_tuned" if not self.checkpoint else "fine_tuned"
        self.last_error: str | None = None
        self._model: Any = None
        self._processor: Any = None
        self._tokenizer: Any = None
        self._labels: dict[int, str] = {}
        self._device: Any = None
        self._lock = threading.Lock()

    def _load(self) -> None:
        """Load the model, tokenizer or processor, and validated label map on demand."""
        if self._model is not None:
            return
        if not self.checkpoint:
            raise ModelNotConfigured(
                f"{self.name} has no fine-tuned checkpoint configured."
            )
        try:
            import torch  # noqa: F401 - imported for the side effect/check
            from transformers import (  # type: ignore[import-not-found]
                AutoModelForSequenceClassification,
                AutoTokenizer,
            )
        except ImportError as exc:
            raise ModelLoadError(
                "The ML dependencies are not installed. Run "
                "`pip install -r requirements-ml.txt`."
            ) from exc

        try:
            self._device = _resolve_device(self.requested_device)
            if self.name == "layoutlmv3":
                from transformers import (  # type: ignore[import-not-found]
                    LayoutLMv3ForSequenceClassification,
                    LayoutLMv3Processor,
                )

                self._processor = LayoutLMv3Processor.from_pretrained(
                    self.checkpoint,
                    apply_ocr=False,
                )
                self._model = LayoutLMv3ForSequenceClassification.from_pretrained(
                    self.checkpoint
                )
            else:
                self._tokenizer = AutoTokenizer.from_pretrained(self.checkpoint)
                self._model = AutoModelForSequenceClassification.from_pretrained(
                    self.checkpoint
                )
            self._model.to(self._device)
            self._model.eval()
            id2label = {
                int(key): str(value)
                for key, value in self._model.config.id2label.items()
            }
            self._labels = map_id2label(id2label, self.label_config)
        except LabelMapError:
            self.status = "error"
            raise
        except Exception as exc:
            self.status = "error"
            self.last_error = type(exc).__name__
            raise ModelLoadError(
                f"{self.name} could not load its checkpoint."
            ) from exc

        logger.info(
            "Loaded %s checkpoint on %s with %d labels.",
            self.name,
            self._device,
            len(self._labels),
        )

    def load(self) -> None:
        """Thread-safely trigger loading of the configured checkpoint."""
        with self._lock:
            self._load()

    def _predict(self, page: PageResult) -> tuple[Any, bool]:
        """Prepare model inputs for a page and report whether tokens were truncated."""
        raise NotImplementedError

    def _forward(self, inputs: Any) -> Any:
        """Run a no-grad forward pass on prepared model inputs."""
        import torch

        with torch.no_grad():
            return self._model(**inputs)

    def _probabilities(self, outputs: Any) -> list[float]:
        """Convert model logits into a list of softmax class probabilities."""
        import torch

        return torch.softmax(outputs.logits, dim=-1)[0].tolist()

    def predict_page(self, page: PageResult) -> ModelPagePrediction:
        """Predict the canonical document label and confidence for one page."""
        if not self.checkpoint:
            return ModelPagePrediction(
                label=None,
                confidence=None,
                status="not_fine_tuned",
            )
        with self._lock:
            try:
                self._load()
                inputs, truncated = self._predict(page)
                outputs = self._forward(inputs)
                label, confidence = _best_label(
                    self._probabilities(outputs), self._labels, self.name
                )
            except (ModelLoadError, LabelMapError, ModelInferenceError):
                raise
            except Exception as exc:
                raise ModelInferenceError(
                    f"{self.name} inference failed."
                ) from exc

        if truncated:
            logger.warning(
                "%s truncated page %d to %d tokens.",
                self.name,
                page.page_number,
                self.max_tokens,
            )
        return ModelPagePrediction(
            label=label,
            confidence=max(0.0, min(1.0, confidence)),
            status="fine_tuned",
        )


class LayoutLmv3Classifier(_TransformerPageClassifier):
    """LayoutLMv3: OCR words plus their normalized bounding boxes."""

    name = "layoutlmv3"

    def _predict(self, page: PageResult) -> tuple[dict[str, Any], bool]:
        """Encode OCR words and normalized bounding boxes for LayoutLMv3."""
        ocr_words: list[Word] = [
            word for word in page.words if word.text.strip()
        ]
        words = [word.text for word in ocr_words]
        if not words:
            raise ModelInferenceError(
                "LayoutLMv3 needs OCR words and bounding boxes; the page has none."
            )
        boxes = _normalise_boxes(page, ocr_words)

        truncated = self._would_truncate(words)
        encoding = self._processor(
            text=words,
            boxes=boxes,
            truncation=True,
            padding="max_length",
            max_length=self.max_tokens,
            return_tensors="pt",
        )
        inputs = {key: value.to(self._device) for key, value in encoding.items()}
        return inputs, truncated

    def _would_truncate(self, words: list[str]) -> bool:
        """Check whether tokenizing the words exceeds the model token limit."""
        # Padding to max_length means the encoded tensor length cannot tell us
        # whether tokens were dropped, so count tokens before truncation.
        try:
            raw = self._processor.tokenizer(
                words,
                is_split_into_words=True,
                add_special_tokens=True,
            )
            return len(raw["input_ids"]) > self.max_tokens
        except Exception:  # noqa: BLE001 - fall back to a conservative check
            return len(words) > self.max_tokens


class BertClassifier(_TransformerPageClassifier):
    """BERT: OCR text only, with no layout features."""

    name = "bert"

    def _predict(self, page: PageResult) -> tuple[dict[str, Any], bool]:
        """Tokenize page OCR text into BERT input tensors."""
        text = page.text.strip()
        if not text:
            text = " ".join(word.text for word in page.words)
        if not text.strip():
            raise ModelInferenceError("BERT needs OCR text; the page has none.")

        token_count = len(self._tokenizer.tokenize(text))
        truncated = token_count > self.max_tokens
        encoding = self._tokenizer(
            text,
            truncation=True,
            padding="max_length",
            max_length=self.max_tokens,
            return_tensors="pt",
        )
        inputs = {key: value.to(self._device) for key, value in encoding.items()}
        return inputs, truncated
