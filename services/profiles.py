"""Per-document-type extraction profiles.

Classification happens after page extraction, so the pipeline cannot know which
field rules to run in advance. Instead, each supported type declares the field
keys that are meaningful for it. ``apply_profile`` keeps those fields, drops
unrelated guesses, and leaves ``unknown`` documents untouched so the manual
schema flow still sees every extracted value.

Profiles do not change the versioned ``DocumentResult`` contract; they only
filter the generic field results that feed the suggested schema and review UI.
"""

from __future__ import annotations

from dataclasses import dataclass

from schemas import DocumentResult

from services.classification import CONTENT_DOCUMENT_TYPES


@dataclass(frozen=True)
class DocumentProfile:
    label: str
    field_keys: tuple[str, ...] | None


PROFILES: dict[str, DocumentProfile] = {
    "invoice": DocumentProfile(
        "invoice",
        (
            "invoice_no",
            "invoice_date",
            "due_date",
            "purchase_order",
            "vendor_name",
            "customer_name",
            "subtotal",
            "tax",
            "total",
            "payment_method",
            "phone",
            "email",
            "address",
        ),
    ),
    "receipt": DocumentProfile(
        "receipt",
        (
            "invoice_no",
            "invoice_date",
            "vendor_name",
            "payment_method",
            "cashier",
            "subtotal",
            "tax",
            "total",
            "phone",
            "address",
        ),
    ),
    "form": DocumentProfile(
        "form",
        (
            "student_name",
            "roll_no",
            "date_of_birth",
            "course",
            "phone",
            "email",
            "address",
        ),
    ),
    "evaluation_sheet": DocumentProfile(
        "evaluation_sheet",
        (
            "student_name",
            "roll_no",
            "subject",
            "marks_obtained",
            "max_marks",
            "grade",
            "semester",
        ),
    ),
    "prescription": DocumentProfile(
        "prescription",
        (
            "patient_name",
            "prescription_date",
            "diagnosis",
            "medicine",
            "dosage",
            "doctor_name",
            "clinic_name",
        ),
    ),
    "unknown": DocumentProfile("unknown", None),
}

# Guard against a profile drifting away from the document-type list.
assert set(PROFILES) == {*CONTENT_DOCUMENT_TYPES, "unknown"}


def profile_for(label: str) -> DocumentProfile:
    """Return the extraction profile for a document type label."""
    return PROFILES.get(label, PROFILES["unknown"])


def apply_profile(result: DocumentResult) -> int:
    """Keep only fields relevant to the detected type.

    Returns the number of field values removed. Unknown documents and unknown
    labels keep every extracted field, which is what manual schema mode needs.
    """
    profile = profile_for(result.document_type.label)
    if profile.field_keys is None:
        return 0

    allowed = set(profile.field_keys)
    order = {key: index for index, key in enumerate(profile.field_keys)}
    removed = 0

    for page in result.pages:
        kept = [field for field in page.fields if field.key in allowed]
        removed += len(page.fields) - len(kept)
        kept.sort(key=lambda field: order.get(field.key, len(order)))
        page.fields = kept

    return removed
