from __future__ import annotations

import json
import uuid
from typing import Any

from db import create_template, delete_template, get_template, list_templates
from schemas import OutputSchema


class TemplateError(ValueError):
    """A saved template is invalid or cannot be found."""


def _serialise(template: dict[str, Any]) -> dict[str, Any]:
    """Validate and convert a database template row into a dictionary."""
    try:
        schema = OutputSchema.model_validate_json(template["schema_json"])
    except (KeyError, ValueError):
        raise TemplateError("This template contains an invalid schema.")
    return {
        "id": template["id"],
        "name": template["name"],
        "created_at": template["created_at"],
        "schema": schema.model_dump(mode="json"),
    }


def list_saved_templates(user_id: str | None = None) -> list[dict[str, Any]]:
    """Return all valid saved output templates."""
    templates = []
    for row in list_templates(user_id=user_id):
        try:
            templates.append(_serialise(row))
        except TemplateError:
            continue
    return templates


def get_saved_template(
    template_id: str,
    user_id: str | None = None,
) -> dict[str, Any] | None:
    """Return a single saved template belonging to the user, or None."""
    row = get_template(template_id, user_id=user_id)
    return _serialise(row) if row is not None else None


def save_schema_template(
    name: str,
    schema: OutputSchema,
    user_id: str | None = None,
) -> dict[str, Any]:
    """Validate and save a new schema template for the user."""
    cleaned = " ".join((name or "").split()).strip()
    if not cleaned:
        raise TemplateError("Template name is required.")
    if len(cleaned) > 120:
        raise TemplateError("Template name must be 120 characters or fewer.")
    template_id = uuid.uuid4().hex
    row = create_template(
        template_id,
        cleaned,
        json.dumps(schema.model_dump(mode="json"), ensure_ascii=False),
        user_id=user_id,
    )
    return _serialise(row)


def delete_schema_template(template_id: str, user_id: str | None = None) -> bool:
    """Delete a saved template belonging to the user and return whether it existed."""
    return delete_template(template_id, user_id=user_id)
