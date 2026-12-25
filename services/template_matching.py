"""Match saved output templates against the sources extracted from a document.

Template matching is a recommendation only. It never loads or saves a schema on
the user's behalf; the review page shows matching templates first and the user
still has to choose one and approve the schema.

A template is scored by the share of its field/table-column sources that exist
in the current result. A template with an unavailable required column scores
zero so it cannot be recommended silently.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from schemas import DocumentResult, OutputSchema


@dataclass(frozen=True)
class TemplateMatch:
    template_id: str
    name: str
    score: float
    matched: int
    total: int
    missing_required: tuple[str, ...]

    def as_dict(self) -> dict[str, Any]:
        """Serialize the template match summary as a dictionary."""
        return {
            "template_id": self.template_id,
            "name": self.name,
            "score": round(self.score, 4),
            "matched": self.matched,
            "total": self.total,
            "missing_required": list(self.missing_required),
        }


def _normalise_header(value: str) -> str:
    """Collapse whitespace and casefold a table header for matching."""
    return " ".join((value or "").split()).casefold()


def _source_index(
    result: DocumentResult,
) -> tuple[set[str], dict[str, set[str]]]:
    """Index all field keys and normalized table headers in a document."""
    fields: set[str] = set()
    tables: dict[str, set[str]] = {}
    for page in result.pages:
        fields.update(field.key for field in page.fields)
        for table in page.tables:
            headers = tables.setdefault(table.table_id, set())
            headers.update(_normalise_header(header) for header in table.headers)
    return fields, tables


def _schema_from_template(template: Any) -> OutputSchema:
    """Extract and validate an OutputSchema from a template object."""
    if isinstance(template, OutputSchema):
        return template
    payload = template.get("schema") if isinstance(template, dict) else None
    if payload is None:
        raise ValueError("template is missing a schema")
    return OutputSchema.model_validate(payload)


def score_template(
    result: DocumentResult,
    template: dict[str, Any] | OutputSchema,
    *,
    template_id: str | None = None,
    name: str | None = None,
) -> TemplateMatch:
    """Score how well a saved template matches a document's sources."""
    schema = _schema_from_template(template)
    fields, tables = _source_index(result)

    matched = 0
    total = 0
    missing_required: list[str] = []

    for sheet in schema.sheets:
        for column in sheet.columns:
            source = column.source
            if source.kind == "field":
                total += 1
                if source.field_key in fields:
                    matched += 1
                elif column.required:
                    missing_required.append(f"{sheet.name}.{column.header}")
            elif source.kind == "table_column":
                total += 1
                headers = tables.get(source.table_id or "", set())
                if _normalise_header(source.header or "") in headers:
                    matched += 1
                elif column.required:
                    missing_required.append(f"{sheet.name}.{column.header}")

    score = matched / total if total else 0.0
    if missing_required:
        score = 0.0

    if template_id is None:
        template_id = template.get("id", "") if isinstance(template, dict) else ""
    if name is None:
        name = (
            template.get("name", "Saved template")
            if isinstance(template, dict)
            else "Saved template"
        )

    return TemplateMatch(
        template_id=str(template_id or ""),
        name=str(name or "Saved template"),
        score=score,
        matched=matched,
        total=total,
        missing_required=tuple(missing_required),
    )


def rank_templates(
    result: DocumentResult,
    templates: Sequence[dict[str, Any] | OutputSchema],
    limit: int = 3,
) -> list[TemplateMatch]:
    """Return the top matching templates sorted by score and coverage."""
    matches: list[TemplateMatch] = []
    for template in templates:
        try:
            match = score_template(result, template)
        except ValueError:
            continue
        if match.template_id and match.score > 0:
            matches.append(match)

    matches.sort(key=lambda item: (-item.score, -item.total, item.name.casefold()))
    return matches[: max(0, limit)]
