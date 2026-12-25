"""Per-document-type required/optional field schemas.

The schema is data, not code: it lives in ``ml/field_schemas.json`` so required
fields can be adjusted for an organisation without touching the pipeline. The
``aliases`` list maps existing extraction keys (for example ``invoice_no``) to
canonical schema keys (``invoice_number``) so extraction is never duplicated.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .errors import FieldSchemaError
from .taxonomy import CANONICAL_LABELS

FIELD_DATA_TYPES = {"text", "integer", "decimal", "date", "boolean"}
FIELD_KEY_PATTERN = re.compile(r"^[a-z0-9_]+$")


def _normalise_key(value: str) -> str:
    """Convert a string into a lowercase underscore-separated key."""
    return re.sub(r"[^a-z0-9]+", "_", str(value).strip().lower()).strip("_")


@dataclass(frozen=True)
class FieldSpec:
    key: str
    label: str
    data_type: str
    required: bool
    aliases: tuple[str, ...] = ()
    pattern: str | None = None
    description: str = ""
    context_scan: bool = False
    pattern_re: re.Pattern[str] | None = field(
        default=None, repr=False, compare=False
    )

    def matches_key(self, key: str) -> bool:
        """Return True if the given key matches this field's key or any alias."""
        return key == self.key or key in self.aliases


@dataclass(frozen=True)
class DocumentFieldSchema:
    document_type: str
    fields: tuple[FieldSpec, ...]


def _compile_pattern(pattern: str, key: str) -> re.Pattern[str]:
    """Compile a case-insensitive regex pattern for a field or raise FieldSchemaError."""
    try:
        return re.compile(pattern, re.IGNORECASE)
    except re.error as exc:
        raise FieldSchemaError(
            f"Field '{key}' has an invalid pattern: {exc}"
        ) from exc


def _parse_field(payload: object, document_type: str) -> FieldSpec:
    """Validate and parse a single field definition from schema JSON."""
    if not isinstance(payload, dict):
        raise FieldSchemaError(
            f"Every field in '{document_type}' must be a JSON object."
        )

    key = payload.get("key")
    label = payload.get("label")
    data_type = payload.get("data_type")
    required = payload.get("required")

    if not isinstance(key, str) or not FIELD_KEY_PATTERN.fullmatch(key):
        raise FieldSchemaError(
            f"'{document_type}' contains an invalid field key: {key!r}"
        )
    if not isinstance(label, str) or not label.strip():
        raise FieldSchemaError(f"Field '{key}' must have a non-empty label.")
    if data_type not in FIELD_DATA_TYPES:
        raise FieldSchemaError(
            f"Field '{key}' has unsupported data_type '{data_type}'."
        )
    if not isinstance(required, bool):
        raise FieldSchemaError(f"Field '{key}' must set required to true or false.")

    raw_aliases = payload.get("aliases", [])
    if raw_aliases is None:
        raw_aliases = []
    if not isinstance(raw_aliases, list) or not all(
        isinstance(item, str) for item in raw_aliases
    ):
        raise FieldSchemaError(f"Field '{key}' aliases must be a list of strings.")
    aliases: list[str] = []
    for item in raw_aliases:
        normalized = _normalise_key(item)
        if normalized and normalized not in aliases:
            aliases.append(normalized)

    pattern = payload.get("pattern")
    if pattern is not None and not isinstance(pattern, str):
        raise FieldSchemaError(f"Field '{key}' pattern must be a string.")
    description = payload.get("description", "")
    if not isinstance(description, str):
        raise FieldSchemaError(f"Field '{key}' description must be a string.")
    context_scan = payload.get("context_scan", False)
    if not isinstance(context_scan, bool):
        raise FieldSchemaError(f"Field '{key}' context_scan must be true or false.")

    return FieldSpec(
        key=key,
        label=label.strip(),
        data_type=data_type,
        required=required,
        aliases=tuple(aliases),
        pattern=pattern or None,
        description=description.strip(),
        context_scan=context_scan,
        pattern_re=_compile_pattern(pattern, key) if pattern else None,
    )


def _parse_schema(document_type: str, payload: object) -> DocumentFieldSchema:
    """Validate and parse the field list for one document type."""
    if not isinstance(payload, dict):
        raise FieldSchemaError(
            f"Document type '{document_type}' must contain a JSON object."
        )
    raw_fields = payload.get("fields")
    if not isinstance(raw_fields, list):
        raise FieldSchemaError(
            f"Document type '{document_type}' must contain a 'fields' list."
        )

    fields: list[FieldSpec] = []
    keys: set[str] = set()
    aliases: dict[str, str] = {}
    for raw_field in raw_fields:
        spec = _parse_field(raw_field, document_type)
        if spec.key in keys:
            raise FieldSchemaError(
                f"Document type '{document_type}' repeats field '{spec.key}'."
            )
        keys.add(spec.key)
        for alias in spec.aliases:
            if alias in aliases and aliases[alias] != spec.key:
                raise FieldSchemaError(
                    f"Alias '{alias}' is used by both '{aliases[alias]}' "
                    f"and '{spec.key}' in '{document_type}'."
                )
            aliases[alias] = spec.key
        fields.append(spec)

    return DocumentFieldSchema(document_type=document_type, fields=tuple(fields))


def load_field_schemas(path: str | Path) -> dict[str, DocumentFieldSchema]:
    """Load and validate ``ml/field_schemas.json``."""

    source = Path(path)
    if not source.is_file():
        raise FieldSchemaError(f"The field schema file was not found: {source.name}.")

    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise FieldSchemaError(
            f"The field schema file could not be read: {source.name}."
        ) from exc

    if not isinstance(payload, dict):
        raise FieldSchemaError("The field schema file must contain a JSON object.")

    schemas: dict[str, DocumentFieldSchema] = {}
    for raw_type, raw_schema in payload.items():
        if not isinstance(raw_type, str):
            raise FieldSchemaError("Every document type must be a string.")
        document_type = _normalise_key(raw_type)
        if document_type not in CANONICAL_LABELS:
            raise FieldSchemaError(
                f"Unknown document type in the field schema: '{raw_type}'."
            )
        if document_type in schemas:
            raise FieldSchemaError(
                f"Document type '{document_type}' is defined more than once."
            )
        schemas[document_type] = _parse_schema(document_type, raw_schema)

    return schemas


def schema_for(
    document_type: str,
    schemas: dict[str, DocumentFieldSchema],
) -> DocumentFieldSchema | None:
    """Return the field schema for a document type, if one is defined."""
    return schemas.get(document_type)
