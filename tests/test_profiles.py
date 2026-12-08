from __future__ import annotations

from schemas import (
    DocumentResult,
    DocumentType,
    FieldValue,
    PageResult,
    SourceRef,
    Word,
)
from services.fields import FIELD_RULES, extract_fields
from services.profiles import PROFILES, apply_profile


def word(text: str, x: float, y: float, width: float = 80) -> Word:
    return Word(text=text, bbox=(x, y, x + width, y + 18), confidence=0.96)


def field(key: str, label: str, value: object = None) -> FieldValue:
    return FieldValue(
        key=key,
        label=label,
        raw_value=None if value is None else str(value),
        value=value,
        data_type="text",
        confidence=0.9,
        source=SourceRef(page=1, bbox=(0, 0, 10, 10)),
    )


def result_with(label: str, fields: list[FieldValue]) -> DocumentResult:
    return DocumentResult(
        job_id="p" * 32,
        file_name="profile.png",
        document_type=DocumentType(label=label, confidence=0.9),
        pages=[
            PageResult(
                page_number=1,
                width=600,
                height=800,
                fields=fields,
            )
        ],
    )


def test_every_profile_field_key_exists_in_the_rule_table():
    rules = {rule.key for rule in FIELD_RULES}
    for profile in PROFILES.values():
        if profile.field_keys is not None:
            assert set(profile.field_keys) <= rules


def test_invoice_profile_drops_unrelated_fields_and_orders_columns():
    result = result_with(
        "invoice",
        [
            field("medicine", "Medicine", "Paracetamol"),
            field("total", "Total", 120.0),
            field("marks_obtained", "Marks Obtained", 82),
            field("invoice_no", "Invoice No", "1042"),
        ],
    )

    removed = apply_profile(result)

    assert removed == 2
    assert [item.key for item in result.pages[0].fields] == ["invoice_no", "total"]


def test_unknown_profile_keeps_every_field():
    result = result_with(
        "unknown",
        [
            field("invoice_no", "Invoice No", "1042"),
            field("medicine", "Medicine", "Paracetamol"),
        ],
    )

    assert apply_profile(result) == 0
    assert len(result.pages[0].fields) == 2


def test_extraction_supports_form_and_prescription_fields():
    form = {
        item.key: item
        for item in extract_fields(
            [
                word("Course", 40, 40),
                word("Data", 120, 40),
                word("Entry", 160, 40),
                word("Date", 40, 80),
                word("of", 84, 80, 20),
                word("Birth", 110, 80, 46),
                word("01/02/2000", 164, 80, 100),
            ],
            1,
        )
    }
    assert form["course"].value == "Data Entry"
    assert form["date_of_birth"].value == "2000-02-01"

    prescription = {
        item.key: item
        for item in extract_fields(
            [
                word("Patient", 40, 40),
                word("Asha", 110, 40),
                word("Diagnosis", 40, 80),
                word("Fever", 130, 80),
                word("Medicine", 40, 120),
                word("Paracetamol", 130, 120),
                word("Dosage", 40, 160),
                word("Twice", 110, 160),
                word("daily", 154, 160),
            ],
            1,
        )
    }
    assert prescription["patient_name"].value == "Asha"
    assert prescription["diagnosis"].value == "Fever"
    assert prescription["medicine"].value == "Paracetamol"
    assert prescription["dosage"].value == "Twice daily"


def test_extraction_supports_evaluation_sheet_fields():
    fields = {
        item.key: item
        for item in extract_fields(
            [
                word("Subject", 40, 40),
                word("Mathematics", 120, 40, 90),
                word("Max", 40, 80),
                word("Marks", 80, 80, 44),
                word("100", 130, 80, 30),
                word("Marks", 40, 120),
                word("Obtained", 88, 120, 68),
                word("82", 162, 120, 30),
                word("Grade", 40, 160),
                word("A", 100, 160, 18),
            ],
            1,
        )
    }
    assert fields["subject"].value == "Mathematics"
    assert fields["max_marks"].value == 100
    assert fields["marks_obtained"].value == 82
    assert fields["grade"].value == "A"
