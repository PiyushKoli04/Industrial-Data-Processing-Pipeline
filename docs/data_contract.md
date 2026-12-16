# Data contract

The shared contract is `DocumentResult` v1. It is defined with Pydantic v2 in
`schemas/document_result.py`. Unknown keys are rejected. `contract_version` must
be `"1.0"`; a shape change requires a new version and updated contract tests.

## DocumentResult

```json
{
  "contract_version": "1.0",
  "job_id": "9f2c1a",
  "file_name": "receipt_01.pdf",
  "document_type": {"label": "receipt", "confidence": 0.82},
  "pages": [
    {
      "page_number": 1,
      "width": 2480,
      "height": 3508,
      "text": "Example Store ...",
      "words": [
        {"text": "INV-1042", "bbox": [120, 80, 310, 115], "confidence": 0.97}
      ],
      "fields": [
        {
          "key": "invoice_no",
          "label": "Invoice No",
          "raw_value": "INV-1042",
          "value": "INV-1042",
          "data_type": "text",
          "confidence": 0.97,
          "source": {"page": 1, "bbox": [120, 80, 310, 115]},
          "flags": []
        }
      ],
      "tables": [
        {
          "table_id": "t1",
          "bbox": [100, 900, 2300, 2600],
          "headers": ["Item", "Qty", "Price", "Total"],
          "rows": [
            {
              "cells": [
                {"text": "Notebook", "bbox": [110, 950, 700, 990], "confidence": 0.95}
              ]
            }
          ]
        }
      ]
    }
  ],
  "proposed_schema": null,
  "review_required": true
}
```

### Rules

- `raw_value` is never overwritten. `value` holds the normalized value.
- Missing or unreadable data is `null` and flagged; it is never guessed.
- Confidence below `LOW_CONFIDENCE_THRESHOLD` (default `0.75`) sets a review flag.
- Bounding boxes are `[x0, y0, x1, y1]` in source-page pixels, with
  `x1 >= x0`, `y1 >= y0` and no negative coordinates.
- `page_number` values are unique within a document.
- `document_type.label` is one of `receipt`, `invoice`, `evaluation_sheet`,
  `prescription`, `form` or `unknown`. `unknown` uses confidence `0.0`.
- `proposed_schema` stays `null` until the user approves a schema. A suggestion
  is stored separately and is not part of the approved result.
- `review_required` is a UI hint, not an approval.

## OutputSchema

```json
{
  "version": "1.0",
  "sheets": [
    {
      "name": "Receipts",
      "record_mode": "document",
      "columns": [
        {
          "key": "invoice_no",
          "header": "Invoice Number",
          "type": "text",
          "source": {"kind": "field", "field_key": "invoice_no"},
          "required": true
        },
        {
          "key": "invoice_date",
          "header": "Invoice Date",
          "type": "date",
          "source": {"kind": "field", "field_key": "invoice_date"},
          "required": false
        }
      ]
    }
  ]
}
```

- Column types: `text`, `integer`, `decimal`, `date`, `boolean`.
- Source kinds: `field`, `table_column`, `constant`, `blank`.
- Record modes: `document` (one row per file) or `page` (one row per page).
- Sheet names are 1–31 characters and cannot contain `[]:*?/\`.
- Column keys and headers are unique within a sheet.
- `source_file` and `source_page` are special system columns. They are filled
  automatically even when their source kind is `blank`.

## Excel rules

- One row per record; headers in row 1.
- Bold header row, frozen at `A2`, autofilter enabled.
- Number and date columns use explicit Excel formats.
- IDs and reference numbers are written as text so leading zeros survive.
- Low-confidence cells are highlighted and carry a comment.
- A `Review Required` sheet lists file, page, field, raw value, confidence and
  reason when there are issues.
- `Source File` and `Source Page` columns are added by the schema suggestion and
  can be removed in the schema editor.
- Raw values that differ from normalized values remain available in the review
  sheet and result JSON.

## Sidecar files

These are UI and audit metadata, not part of the versioned contract:

| File | Contents |
|---|---|
| `results/<job_id>.meta.json` | OCR engine, PSM, skew angle, preprocessing steps, per-page confidence and counts. |
| `results/<job_id>.suggestion.json` | Suggested schema, validation status, fallback reason and approval metadata. |

## Storage names

- The uploaded file is stored as `uploads/<job_id>/source.<ext>`.
- The original display name is stored in `jobs.file_name` only.
- Job IDs are validated before any path is built.
- Results and exports are addressed by job ID, not by user-supplied names.

## Versioning

1. Add or change fields only with a contract-version bump.
2. Update `schemas/`, the contract tests and this document together.
3. Keep older result files loadable, or migrate them explicitly.
4. Never put page images, OCR metadata or unapproved suggestions into the
   versioned contract; use the sidecar files.
