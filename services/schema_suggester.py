"""Schema suggestions with an always-available offline fallback.

The compact ``SchemaSummary`` is the only document context sent to a model.
Raw page text is excluded unless ``SCHEMA_SUGGESTION_INCLUDE_TEXT`` is on.
Every model response is parsed with Pydantic and checked against the actual
extracted sources before it can be persisted. Invalid output is retried once
with the validation error, then the deterministic rules schema is used.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Mapping, Protocol

import httpx
from pydantic import ValidationError

from schemas import (
    DocumentResult,
    OutputSchema,
    SchemaSummary,
    SuggestionRecord,
)
from services.schema_builder import suggest_schema

logger = logging.getLogger(__name__)

SUGGESTER_SOURCES = {"rules", "local", "hosted"}
MAX_SUMMARY_FIELDS = 40
MAX_SUMMARY_TABLES = 10
MAX_SAMPLE_VALUES = 3
MAX_SAMPLE_VALUE_CHARS = 80
MAX_TABLE_SAMPLE_ROWS = 3
MAX_TABLE_SAMPLE_CHARS = 60
MAX_TEXT_EXCERPT_CHARS = 2000
MAX_SUGGESTED_SHEETS = 5
MAX_SUGGESTED_COLUMNS = 40
MAX_ERROR_DETAILS = 800
MODEL_MAX_TOKENS = 2048


class SuggestionError(Exception):
    """Base class for schema-suggestion failures."""


class SuggestionInvalid(SuggestionError):
    """The model returned invalid JSON or a schema that fails validation."""


class SuggestionUnavailable(SuggestionError):
    """The configured model endpoint is disabled, missing or unreachable."""


class SchemaSuggester(Protocol):
    """A source of Excel structure proposals."""

    name: str

    def suggest(self, result: DocumentResult) -> OutputSchema | None:
        """Return a proposed schema or ``None`` when no proposal is possible."""


def _now() -> str:
    """Return the current local timestamp in ISO format."""
    return datetime.now().isoformat(timespec="seconds")


def _truncate(value: Any, limit: int) -> str:
    """Collapse whitespace and truncate a value to the given length."""
    text = " ".join(str(value or "").split())
    return text[:limit]


def _normalise_header(value: str) -> str:
    """Lowercase and collapse whitespace in a table header."""
    return " ".join((value or "").strip().lower().split())


def _as_bool(value: Any) -> bool:
    """Convert a config value to a boolean."""
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _requested_source(value: Any) -> str:
    """Validate and normalize the configured schema suggester source."""
    source = str(value or "rules").strip().lower()
    if source not in SUGGESTER_SOURCES:
        raise SuggestionUnavailable(
            "SCHEMA_SUGGESTER must be rules, local or hosted; using the built-in rules fallback."
        )
    return source


def build_schema_summary(
    result: DocumentResult,
    *,
    include_text: bool = False,
) -> SchemaSummary:
    """Build the minimal document summary used by schema suggesters."""
    field_index: dict[str, dict[str, Any]] = {}
    for page in result.pages:
        for field_value in page.fields:
            item = field_index.get(field_value.key)
            if item is None:
                item = field_index[field_value.key] = {
                    "key": field_value.key,
                    "label": field_value.label,
                    "data_type": field_value.data_type,
                    "occurrences": 0,
                    "pages": [],
                    "sample_values": [],
                }
            item["occurrences"] += 1
            if page.page_number not in item["pages"]:
                item["pages"].append(page.page_number)
            sample = field_value.value
            if sample is None:
                sample = field_value.raw_value
            text = _truncate(sample, MAX_SAMPLE_VALUE_CHARS)
            if (
                text
                and text not in item["sample_values"]
                and len(item["sample_values"]) < MAX_SAMPLE_VALUES
            ):
                item["sample_values"].append(text)

    table_index: dict[tuple[str, tuple[str, ...]], dict[str, Any]] = {}
    for page in result.pages:
        for table in page.tables:
            if not table.headers:
                continue
            signature = (
                table.table_id,
                tuple(_normalise_header(header) for header in table.headers),
            )
            item = table_index.get(signature)
            if item is None:
                item = table_index[signature] = {
                    "table_id": table.table_id,
                    "headers": list(table.headers),
                    "row_count": 0,
                    "pages": [],
                    "sample_rows": [],
                }
            item["row_count"] += len(table.rows)
            if page.page_number not in item["pages"]:
                item["pages"].append(page.page_number)
            for row in table.rows:
                if len(item["sample_rows"]) >= MAX_TABLE_SAMPLE_ROWS:
                    break
                item["sample_rows"].append(
                    [
                        _truncate(cell.text, MAX_TABLE_SAMPLE_CHARS)
                        for cell in row.cells
                    ]
                )

    text_excerpt = None
    if include_text:
        text = "\n".join(page.text for page in result.pages).strip()
        if text:
            text_excerpt = text[:MAX_TEXT_EXCERPT_CHARS]

    return SchemaSummary(
        document_type=result.document_type,
        page_count=len(result.pages),
        fields=list(field_index.values())[:MAX_SUMMARY_FIELDS],
        tables=list(table_index.values())[:MAX_SUMMARY_TABLES],
        text_excerpt=text_excerpt,
    )


class RuleBasedSchemaSuggester:
    """Deterministic offline suggestion built from extracted fields and tables."""

    name = "rules"

    def suggest(self, result: DocumentResult) -> OutputSchema | None:
        """Generate a schema using the deterministic rules builder."""
        try:
            return suggest_schema(result)
        except Exception as exc:  # noqa: BLE001 - a bad result must not fail a job
            logger.warning(
                "Rule-based schema suggestion failed (%s).", type(exc).__name__
            )
            return None


class OpenAICompatibleClient:
    """Minimal chat-completions client for Ollama and llama.cpp servers."""

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        api_key: str = "",
        timeout: float = 45.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        """Configure the OpenAI-compatible chat-completions client."""
        self.base_url = base_url.strip()
        self.model = model.strip()
        self.api_key = api_key.strip()
        self.timeout = timeout
        self.transport = transport

    @property
    def endpoint(self) -> str:
        """Return the full chat completions endpoint URL."""
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        """Send a JSON-mode chat completion request and return its content."""
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": 0,
            "max_tokens": MODEL_MAX_TOKENS,
            "response_format": {"type": "json_object"},
        }
        try:
            with httpx.Client(
                timeout=httpx.Timeout(self.timeout),
                transport=self.transport,
            ) as client:
                response = client.post(self.endpoint, headers=headers, json=payload)
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise SuggestionUnavailable(
                f"The model endpoint returned HTTP {exc.response.status_code}."
            ) from exc
        except httpx.HTTPError as exc:
            raise SuggestionUnavailable(
                f"The model endpoint could not be reached ({type(exc).__name__})."
            ) from exc

        try:
            data = response.json()
            content = data["choices"][0]["message"]["content"]
        except (ValueError, KeyError, IndexError, TypeError) as exc:
            raise SuggestionUnavailable(
                "The model endpoint returned an unexpected response shape."
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise SuggestionUnavailable("The model endpoint returned an empty response.")
        return content


def _strip_code_fence(raw: str) -> str:
    """Remove surrounding markdown code fences from a model response."""
    text = raw.strip()
    if not text.startswith("```"):
        return text
    lines = text.splitlines()
    if lines:
        lines = lines[1:]
    if lines and lines[-1].strip().startswith("```"):
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _validation_message(exc: ValidationError) -> str:
    """Format the first few Pydantic validation errors into a short message."""
    details: list[str] = []
    for error in exc.errors()[:5]:
        location = ".".join(str(part) for part in error.get("loc", ()))
        message = str(error.get("msg") or "invalid value")
        details.append(f"{location}: {message}" if location else message)
    return "; ".join(details)[:MAX_ERROR_DETAILS]


def validate_suggested_schema(
    schema: OutputSchema,
    result: DocumentResult,
) -> None:
    """Reject schemas that reference sources which do not exist in the result."""
    if len(schema.sheets) > MAX_SUGGESTED_SHEETS:
        raise SuggestionInvalid(
            f"The suggestion has more than {MAX_SUGGESTED_SHEETS} sheets."
        )

    field_keys = {
        field_value.key
        for page in result.pages
        for field_value in page.fields
    }
    table_headers = {
        (table.table_id, _normalise_header(header))
        for page in result.pages
        for table in page.tables
        for header in table.headers
    }

    total_columns = 0
    mapped_sources: set[str] = set()
    for sheet in schema.sheets:
        total_columns += len(sheet.columns)
        if total_columns > MAX_SUGGESTED_COLUMNS:
            raise SuggestionInvalid(
                f"The suggestion has more than {MAX_SUGGESTED_COLUMNS} columns."
            )
        for column in sheet.columns:
            source = column.source
            if source.kind == "constant":
                raise SuggestionInvalid(
                    "Constant sources are not allowed in a suggested schema."
                )
            if source.kind == "field":
                if source.field_key not in field_keys:
                    raise SuggestionInvalid(
                        f"The field '{source.field_key}' was not found in the document."
                    )
                marker = f"field:{source.field_key}"
            elif source.kind == "table_column":
                marker = (
                    f"table:{source.table_id}:"
                    f"{_normalise_header(source.header or '')}"
                )
                pair = (
                    source.table_id,
                    _normalise_header(source.header or ""),
                )
                if pair not in table_headers:
                    raise SuggestionInvalid(
                        "A table column uses a table id and header that were not found."
                    )
            else:
                continue
            if marker in mapped_sources:
                raise SuggestionInvalid(
                    "The suggestion maps the same source to more than one column."
                )
            mapped_sources.add(marker)

    if not mapped_sources:
        raise SuggestionInvalid(
            "The suggestion does not map any extracted field or table column."
        )


def parse_suggested_schema(raw: str, result: DocumentResult) -> OutputSchema:
    """Parse and validate a model response. Raises ``SuggestionInvalid``."""
    text = _strip_code_fence(raw)
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise SuggestionInvalid("The response was not valid JSON.") from exc
    if not isinstance(payload, dict):
        raise SuggestionInvalid("The response must be a single JSON object.")
    try:
        schema = OutputSchema.model_validate(payload)
    except ValidationError as exc:
        raise SuggestionInvalid(
            "The proposed schema failed validation: " + _validation_message(exc)
        ) from exc
    validate_suggested_schema(schema, result)
    return schema


def _system_prompt() -> str:
    """Return the system prompt instructing the model to emit schema JSON."""
    return (
        "You design an Excel output schema for data extracted from one document. "
        "Return exactly one JSON object and no markdown. The object must have "
        '"version": "1.0" and a "sheets" array. Each sheet has name (maximum 31 '
        "characters, no []:*?/\\), record_mode 'document' or 'page', and columns. "
        "Each column has key (lowercase letters, digits and underscores), header, "
        "type (text, integer, decimal, date or boolean), source, and optional "
        "required. source must be one of "
        '{"kind":"field","field_key":"..."}, '
        '{"kind":"table_column","table_id":"...","header":"..."}, or '
        '{"kind":"blank"}. Never use constant sources and never invent data '
        "values. Only reference field keys, table ids and table headers that "
        "appear in the summary. Use one document-mode sheet for fields and one "
        "page-mode sheet per table. Use at most 5 sheets and 40 columns. "
        "Return JSON only."
    )


def build_prompt(summary: SchemaSummary) -> tuple[str, str]:
    """Build the system and user prompt pair for a schema summary."""
    summary_json = json.dumps(
        summary.model_dump(mode="json"), ensure_ascii=False, indent=2
    )
    user_prompt = (
        "Create the output schema from this document summary.\n\n"
        f"Document summary:\n{summary_json}\n\n"
        "Return the schema JSON now."
    )
    return _system_prompt(), user_prompt


class _HttpSchemaSuggester:
    """Shared implementation for optional local and hosted model adapters."""

    name = "local"

    def __init__(
        self,
        client: OpenAICompatibleClient,
        *,
        include_text: bool = False,
    ) -> None:
        """Store the HTTP client and text-inclusion flag for suggestions."""
        self.client = client
        self.include_text = include_text

    @property
    def model(self) -> str:
        """Return the configured model name."""
        return self.client.model

    def complete_json(self, system_prompt: str, user_prompt: str) -> str:
        """Delegate a JSON completion request to the underlying client."""
        return self.client.complete_json(system_prompt, user_prompt)

    def suggest(self, result: DocumentResult) -> OutputSchema | None:
        """Request, parse, and validate a schema suggestion from the model."""
        summary = build_schema_summary(result, include_text=self.include_text)
        system_prompt, user_prompt = build_prompt(summary)
        raw = self.client.complete_json(system_prompt, user_prompt)
        return parse_suggested_schema(raw, result)


class LocalSchemaSuggester(_HttpSchemaSuggester):
    """Schema suggestion from a locally configured OpenAI-compatible model."""

    name = "local"


class HostedSchemaSuggester(_HttpSchemaSuggester):
    """Opt-in schema suggestion from a hosted OpenAI-compatible model."""

    name = "hosted"


def select_suggester(
    config: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
) -> SchemaSuggester:
    """Build the configured suggester or raise ``SuggestionUnavailable``."""
    source = _requested_source(config.get("SCHEMA_SUGGESTER", "rules"))
    include_text = _as_bool(config.get("SCHEMA_SUGGESTION_INCLUDE_TEXT", False))
    if source == "rules":
        return RuleBasedSchemaSuggester()

    if source == "local":
        base_url = str(config.get("LOCAL_LLM_BASE_URL") or "").strip()
        model = str(config.get("LOCAL_LLM_MODEL") or "").strip()
        if not base_url or not model:
            raise SuggestionUnavailable(
                "Built-in suggestions are not configured; set LOCAL_LLM_BASE_URL "
                "and LOCAL_LLM_MODEL."
            )
        client = OpenAICompatibleClient(
            base_url,
            model,
            api_key=str(config.get("LOCAL_LLM_API_KEY") or ""),
            timeout=float(config.get("LOCAL_LLM_TIMEOUT") or 45),
            transport=transport,
        )
        return LocalSchemaSuggester(client, include_text=include_text)

    if not _as_bool(config.get("HOSTED_LLM_ENABLED", False)):
        raise SuggestionUnavailable(
            "Hosted suggestions are disabled; using the built-in rules fallback."
        )
    base_url = str(config.get("HOSTED_LLM_BASE_URL") or "").strip()
    model = str(config.get("HOSTED_LLM_MODEL") or "").strip()
    if not base_url or not model:
        raise SuggestionUnavailable(
            "Hosted suggestions are enabled but HOSTED_LLM_BASE_URL or "
            "HOSTED_LLM_MODEL is missing."
        )
    client = OpenAICompatibleClient(
        base_url,
        model,
        api_key=str(config.get("HOSTED_LLM_API_KEY") or ""),
        timeout=float(config.get("HOSTED_LLM_TIMEOUT") or 45),
        transport=transport,
    )
    return HostedSchemaSuggester(client, include_text=include_text)


def canonical_schema(schema: OutputSchema | None) -> str | None:
    """Return a canonical JSON string representation of a schema, or None."""
    if schema is None:
        return None
    return json.dumps(
        schema.model_dump(mode="json"),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def mark_suggestion_approved(
    record: SuggestionRecord | None,
    approved_schema: OutputSchema,
) -> SuggestionRecord | None:
    """Record that the user approved a schema and whether it was edited."""
    if record is None:
        return None
    updated = record.model_copy(deep=True)
    updated.approved_at = _now()
    if updated.suggested_schema is None:
        updated.approved_as_suggested = False
    else:
        updated.approved_as_suggested = canonical_schema(
            updated.suggested_schema
        ) == canonical_schema(approved_schema)
    return updated


def generate_schema_suggestion(
    result: DocumentResult,
    config: Mapping[str, Any],
    *,
    transport: httpx.BaseTransport | None = None,
) -> SuggestionRecord:
    """Generate a suggestion, retrying one invalid model response then falling back."""
    requested = "rules"
    created_at = _now()
    rule_suggester = RuleBasedSchemaSuggester()

    try:
        requested = _requested_source(config.get("SCHEMA_SUGGESTER", "rules"))
    except SuggestionUnavailable as exc:
        return SuggestionRecord(
            source="rules",
            requested_source="rules",
            created_at=created_at,
            attempts=1,
            fallback_reason=str(exc)[:MAX_ERROR_DETAILS],
            suggested_schema=rule_suggester.suggest(result),
        )

    if requested == "rules":
        schema = rule_suggester.suggest(result)
        if schema is not None:
            try:
                validate_suggested_schema(schema, result)
            except SuggestionInvalid:
                schema = None
        return SuggestionRecord(
            source="rules",
            requested_source="rules",
            created_at=created_at,
            attempts=1,
            suggested_schema=schema,
        )

    model_name: str | None = None
    attempts = 0
    last_error: str | None = None
    include_text = _as_bool(config.get("SCHEMA_SUGGESTION_INCLUDE_TEXT", False))

    try:
        suggester = select_suggester(config, transport=transport)
        model_name = getattr(suggester, "model", None)
        summary = build_schema_summary(result, include_text=include_text)
        system_prompt, base_user_prompt = build_prompt(summary)
        feedback = ""
        for attempt in (1, 2):
            attempts = attempt
            user_prompt = base_user_prompt
            if feedback:
                user_prompt += (
                    "\n\nYour previous response was rejected: "
                    f"{feedback}\nReturn a corrected JSON schema."
                )
            raw = suggester.complete_json(system_prompt, user_prompt)
            try:
                schema = parse_suggested_schema(raw, result)
            except SuggestionInvalid as exc:
                last_error = str(exc)
                feedback = last_error
                if attempt == 2:
                    raise
                continue
            return SuggestionRecord(
                source=requested,  # type: ignore[arg-type]
                requested_source=requested,  # type: ignore[arg-type]
                model=model_name,
                created_at=created_at,
                attempts=attempt,
                suggested_schema=schema,
            )
    except (SuggestionInvalid, SuggestionUnavailable) as exc:
        last_error = str(exc)

    fallback = rule_suggester.suggest(result)
    if fallback is not None:
        try:
            validate_suggested_schema(fallback, result)
        except SuggestionInvalid:
            fallback = None

    return SuggestionRecord(
        source="rules",
        requested_source=requested,  # type: ignore[arg-type]
        model=model_name,
        created_at=created_at,
        attempts=attempts,
        fallback_reason=last_error[:MAX_ERROR_DETAILS] if last_error else None,
        suggested_schema=fallback,
    )
