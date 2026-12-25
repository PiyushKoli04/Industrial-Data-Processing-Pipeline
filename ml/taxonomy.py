"""Canonical document labels and checkpoint label-map validation.

Pretrained LayoutLMv3/BERT encoders do not know these categories. A checkpoint
is usable only when every label in its ``config.id2label`` can be mapped to the
canonical taxonomy; otherwise loading fails instead of producing a confident
but meaningless prediction.
"""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import LabelMapError

logger = logging.getLogger(__name__)

CANONICAL_LABELS: tuple[str, ...] = (
    "invoice",
    "receipt",
    "application_form",
    "identity_document",
    "certificate",
    "financial_statement",
    "inspection_report",
    "other_unknown",
)

DEFAULT_ALIASES: dict[str, str] = {
    "invoice": "invoice",
    "tax_invoice": "invoice",
    "sales_invoice": "invoice",
    "receipt": "receipt",
    "sales_receipt": "receipt",
    "form": "application_form",
    "application": "application_form",
    "application_form": "application_form",
    "identity": "identity_document",
    "id": "identity_document",
    "identity_document": "identity_document",
    "id_document": "identity_document",
    "certificate": "certificate",
    "financial_statement": "financial_statement",
    "bank_statement": "financial_statement",
    "inspection_report": "inspection_report",
    "inspection": "inspection_report",
    "evaluation_sheet": "other_unknown",
    "marksheet": "other_unknown",
    "prescription": "other_unknown",
    "unknown": "other_unknown",
    "other": "other_unknown",
    "other_unknown": "other_unknown",
}

DEFAULT_RULES_MAPPING: dict[str, str] = {
    "invoice": "invoice",
    "receipt": "receipt",
    "form": "application_form",
    "evaluation_sheet": "other_unknown",
    "prescription": "other_unknown",
    "financial_statement": "financial_statement",
    "data_table": "other_unknown",
    "unknown": "other_unknown",
}


@dataclass(frozen=True)
class LabelConfig:
    labels: tuple[str, ...]
    aliases: Mapping[str, str]
    rules_mapping: Mapping[str, str]


def _normalise_key(value: str) -> str:
    """Convert a string into a lowercase underscore-separated label key."""
    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")


def load_label_config(path: str | Path | None = None) -> LabelConfig:
    """Load the taxonomy file, falling back to built-in defaults.

    A malformed file is an error: silently ignoring it could make a checkpoint
    label map look valid when it is not.
    """

    if path is None:
        return LabelConfig(
            labels=CANONICAL_LABELS,
            aliases=dict(DEFAULT_ALIASES),
            rules_mapping=dict(DEFAULT_RULES_MAPPING),
        )

    source = Path(path)
    if not source.is_file():
        logger.warning("ML label file %s is missing; using built-in labels.", source)
        return LabelConfig(
            labels=CANONICAL_LABELS,
            aliases=dict(DEFAULT_ALIASES),
            rules_mapping=dict(DEFAULT_RULES_MAPPING),
        )

    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LabelMapError(f"The ML label file could not be read: {source.name}.") from exc

    if not isinstance(payload, dict):
        raise LabelMapError("The ML label file must contain a JSON object.")

    raw_labels = payload.get("labels", list(CANONICAL_LABELS))
    if not isinstance(raw_labels, list) or not all(isinstance(item, str) for item in raw_labels):
        raise LabelMapError("The 'labels' entry must be a list of strings.")
    labels = tuple(_normalise_key(item) for item in raw_labels)
    if len(labels) != len(set(labels)):
        raise LabelMapError("The 'labels' entry contains duplicates.")
    missing = set(CANONICAL_LABELS) - set(labels)
    if missing:
        raise LabelMapError(
            "The ML label file is missing canonical labels: "
            + ", ".join(sorted(missing))
        )

    aliases = dict(DEFAULT_ALIASES)
    raw_aliases = payload.get("aliases", {})
    if raw_aliases:
        if not isinstance(raw_aliases, dict):
            raise LabelMapError("The 'aliases' entry must be a JSON object.")
        for key, value in raw_aliases.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise LabelMapError("Every alias must map a string to a string.")
            target = _normalise_key(value)
            if target not in labels:
                raise LabelMapError(f"Alias '{key}' points to unknown label '{value}'.")
            aliases[_normalise_key(key)] = target

    rules_mapping = dict(DEFAULT_RULES_MAPPING)
    raw_rules = payload.get("rules_mapping", {})
    if raw_rules:
        if not isinstance(raw_rules, dict):
            raise LabelMapError("The 'rules_mapping' entry must be a JSON object.")
        for key, value in raw_rules.items():
            if not isinstance(key, str) or not isinstance(value, str):
                raise LabelMapError("Every rules mapping must map a string to a string.")
            target = _normalise_key(value)
            if target not in labels:
                raise LabelMapError(
                    f"Rules label '{key}' points to unknown label '{value}'."
                )
            rules_mapping[_normalise_key(key)] = target

    return LabelConfig(labels=labels, aliases=aliases, rules_mapping=rules_mapping)


def normalize_label(raw: str | None, config: LabelConfig) -> str | None:
    """Return a canonical label or ``None`` when the raw label is unknown."""

    if raw is None:
        return None
    key = _normalise_key(raw)
    if key in config.labels:
        return key
    return config.aliases.get(key)


def map_id2label(
    id2label: Mapping[int | str, str],
    config: LabelConfig,
) -> dict[int, str]:
    """Validate and convert a checkpoint's label map.

    Unknown labels are fatal. A base encoder usually exposes ``LABEL_0`` etc.;
    treating those as a real prediction would be dishonest.
    """

    if not id2label:
        raise LabelMapError("The checkpoint does not expose a label map.")

    mapped: dict[int, str] = {}
    unknown: list[str] = []
    for raw_id, raw_label in id2label.items():
        try:
            index = int(raw_id)
        except (TypeError, ValueError) as exc:
            raise LabelMapError(f"Checkpoint label id '{raw_id}' is not an integer.") from exc
        canonical = normalize_label(raw_label, config)
        if canonical is None:
            unknown.append(str(raw_label))
            continue
        mapped[index] = canonical

    if unknown:
        raise LabelMapError(
            "The checkpoint contains labels outside the canonical taxonomy: "
            + ", ".join(sorted(set(unknown)))
        )
    if len(mapped) != len(id2label):
        raise LabelMapError("The checkpoint label map could not be fully mapped.")
    return mapped


def rules_label(raw: str | None, config: LabelConfig) -> str:
    """Map an existing rules-classifier label into the canonical taxonomy."""

    if raw is None:
        return "other_unknown"
    key = _normalise_key(raw)
    return config.rules_mapping.get(key) or config.aliases.get(key) or "other_unknown"
