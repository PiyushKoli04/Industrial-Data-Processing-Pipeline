# Document → Excel — Implementation Plan

**Version:** 1.0  
**Date:** 4 December 2026  
**Status:** Ready for execution  
**Based on:** `document_to_excel_project_approach.md`

---

## 1. Executive Summary

Build an offline-first application that converts scanned documents and images into structured Excel workbooks. The first release is a working **OCR → review → manual schema → XLSX** pipeline. Document classification, AI schema suggestions, and online processing are added in later phases on top of the same versioned data contract.

**Confirmed decisions:**

| Decision | Choice |
|---|---|
| User interface | Local Flask web app (`localhost`) |
| OCR engine | Tesseract (English only initially) |
| Language | English |
| Processing mode | Offline only for MVP; online adapter in Phase 5 |
| Output mode | Manual schema first; AI suggestions in Phase 4 |
| Data contract | Versioned Pydantic v2 JSON shared by all engines |
| Export format | XLSX (CSV optional) |

**Effort assumption:** one developer, approximately **3 weeks to MVP**, **9–10 weeks for the full scope** including buffer.

---

## 2. Scope

### MVP (Phases 0–2)

- Upload PDF, JPG, PNG (one document per job; multiple uploads create multiple jobs)
- Extract embedded PDF text; OCR image-only pages
- Preprocess scanned pages (rotate, deskew, denoise, threshold)
- Extract words with bounding boxes and confidence
- Basic key-value and table extraction
- Manually define the Excel structure: columns, types, mapping, sheets
- Review and correct extracted values with confidence highlighting
- Validate data and export a formatted XLSX
- Save and reuse output templates

### Out of scope for MVP

- Document classification and layout-model training
- AI schema suggestions
- Online/remote processing
- Batch processing and queue management
- Guaranteed handwriting recognition
- Multi-language OCR
- Cloud storage or user accounts

---

## 3. Architecture

```text
Browser (Jinja templates + vanilla JS)
                 |
                 v
          Flask application
 Upload -> Job runner -> Ingestion -> Preprocessing -> OCR
                 |                                      |
                 |                                      v
                 |                             Field / table extraction
                 |                                      |
                 |                                      v
                 |                             DocumentResult (JSON)
                 |                                      |
                 +------------------ Review API <---------+
                                    |
                              Schema editor
                                    |
                              Mapping + validation
                                    |
                              Excel exporter (openpyxl)
                                    |
                                  .xlsx
```

**Design rules**

1. OCR, document understanding, and output formatting are separate stages.
2. Every processing engine returns the same versioned `DocumentResult` contract.
3. AI may propose a schema only; it never writes or invents data values.
4. Every extracted value keeps its page, bounding box, confidence, and raw form.
5. Uploaded files and exports live outside publicly served folders.
6. The UI never depends on which OCR engine is active.

---

## 4. Data Contracts

### 4.1 DocumentResult (contract v1)

```json
{
  "contract_version": "1.0",
  "job_id": "9f2c1a",
  "file_name": "receipt_01.pdf",
  "document_type": { "label": "unknown", "confidence": 0.0 },
  "pages": [
    {
      "page_number": 1,
      "width": 2480,
      "height": 3508,
      "text": "Example Store ...",
      "words": [
        {
          "text": "INV-1042",
          "bbox": [120, 80, 310, 115],
          "confidence": 0.97
        }
      ],
      "fields": [
        {
          "key": "invoice_no",
          "label": "Invoice No",
          "raw_value": "INV-1042",
          "value": "INV-1042",
          "data_type": "text",
          "confidence": 0.97,
          "source": { "page": 1, "bbox": [120, 80, 310, 115] },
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
                { "text": "Notebook", "bbox": [110, 950, 700, 990], "confidence": 0.95 }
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

**Rules**

- `raw_value` is never overwritten. `value` holds the normalized value.
- Missing or unreadable data is `null` and flagged; it is never guessed.
- Confidence below `LOW_CONFIDENCE_THRESHOLD` (default `0.75`) sets a review flag.
- `contract_version` must be validated on load and bumped if the shape changes.

### 4.2 OutputSchema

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
          "source": { "kind": "field", "field_key": "invoice_no" },
          "required": true
        },
        {
          "key": "invoice_date",
          "header": "Invoice Date",
          "type": "date",
          "source": { "kind": "field", "field_key": "date" },
          "required": false
        }
      ]
    }
  ]
}
```

**Supported column types:** `text`, `integer`, `decimal`, `date`, `boolean`.  
**Source kinds:** `field`, `table_column`, `constant`, `blank`.  
**Record modes:** `document` (one row per file) or `page` (one row per page).

### 4.3 Excel rules

- One row per record; headers in row 1.
- Bold header row, frozen at `A2`, autofilter enabled.
- Number and date columns use explicit Excel formats.
- IDs and reference numbers are written as text (preserve leading zeros).
- Low-confidence cells highlighted; a `Review Required` sheet lists file, page, field, raw value, confidence, and reason.
- `Source File` and `Source Page` columns added by default, removable in the schema editor.
- Raw values that differ from normalized values remain available in the review sheet and result JSON.

---

## 5. Repository Layout

```text
document-to-excel/
├── app.py                      # Flask entry point and app factory
├── config.py                   # Settings and paths
├── db.py                       # SQLite setup and helpers
├── requirements.txt
├── requirements-dev.txt
├── .env.example
├── README.md
│
├── routes/
│   ├── __init__.py
│   ├── upload.py               # Upload and job creation
│   ├── jobs.py                 # Status, results, page images
│   ├── review.py               # Record edits and validation
│   ├── schemas.py              # Schema CRUD and templates
│   ├── export.py               # XLSX download
│   └── health.py               # Setup and engine checks
│
├── services/
│   ├── ingestion.py            # Validation, PDF/image page extraction
│   ├── preprocessing.py        # Rotation, deskew, denoise, threshold
│   ├── ocr.py                  # OCR interface and Tesseract implementation
│   ├── fields.py               # Key-value extraction
│   ├── tables.py               # Table detection and cell extraction
│   ├── mapping.py              # Schema + result -> records
│   ├── validation.py           # Type and business-rule validation
│   ├── excel_generator.py      # openpyxl export
│   ├── templates_store.py      # Saved schema templates
│   └── cleanup.py              # Retention and file cleanup
│
├── adapters/
│   ├── base.py                 # ProcessingAdapter interface
│   └── offline_adapter.py      # Local pipeline adapter
│
├── schemas/
│   ├── document_result.py      # DocumentResult, Page, Field, Table
│   ├── output_schema.py        # OutputSchema, ColumnSpec
│   └── api.py                  # Request/response models
│
├── templates/
│   ├── base.html
│   ├── index.html              # Upload
│   ├── job.html                # Progress / OCR output
│   ├── review.html             # Review grid + schema editor
│   ├── templates.html          # Saved templates
│   └── error.html
│
├── static/
│   ├── css/app.css
│   └── js/app.js, review.js, schema.js
│
├── data/
│   ├── app.db
│   ├── uploads/
│   ├── pages/
│   ├── results/
│   ├── exports/
│   └── templates/
│
├── tests/
│   ├── unit/
│   ├── integration/
│   ├── golden/
│   └── fixtures/
│
├── scripts/
│   ├── check_setup.py          # Verify Tesseract, versions, paths
│   └── evaluate.py             # OCR/field benchmark report
│
└── docs/
    ├── installation.md
    ├── architecture.md
    └── data_contract.md
```

**Storage rules**

- Uploaded files stored under `data/uploads/<job_id>/` with generated names.
- Original filename kept only in metadata.
- Page images under `data/pages/<job_id>/`.
- Result JSON under `data/results/<job_id>.json`.
- Exports under `data/exports/<job_id>.xlsx`.
- Nothing under `data/` is served directly; downloads pass through Flask routes.
- `data/` is ignored by version control.

---

## 6. API Endpoints

| Method | Endpoint | Purpose |
|---|---|---|
| GET | `/` | Upload page |
| POST | `/api/documents` | Upload one or more files; create jobs |
| GET | `/api/jobs/<job_id>` | Job status and progress |
| GET | `/api/jobs/<job_id>/result` | DocumentResult JSON |
| GET | `/api/jobs/<job_id>/pages/<n>` | Rendered page image |
| PUT | `/api/jobs/<job_id>/records` | Save corrected record values |
| GET | `/api/jobs/<job_id>/validate` | Validate current records |
| POST | `/api/jobs/<job_id>/schema` | Save the output schema |
| GET | `/api/jobs/<job_id>/export.xlsx` | Download the workbook |
| GET | `/api/health` | App, Tesseract, storage checks |
| GET | `/api/templates` | List saved schema templates |
| POST | `/api/templates` | Save a template |
| DELETE | `/api/templates/<id>` | Delete a template |

---

## 7. Phase 0 — Foundation (3 days)

**Goal:** a running skeleton with locked contracts.

1. Initialize repository, virtual environment, `requirements.txt`, lint and test configuration.
2. Implement `config.py` with environment-driven settings:
   - `SECRET_KEY`, `DATA_DIR`, `MAX_UPLOAD_MB`, `RETENTION_HOURS`
   - `TESSERACT_CMD`, `OCR_DPI` (300), `LOW_CONFIDENCE_THRESHOLD` (0.75)
3. Create the Flask app factory, blueprint stubs, base template, and error handlers.
4. Create SQLite tables:
   - `jobs(id, file_name, status, progress, created_at, error, result_path)`
   - `templates(id, name, schema_json, created_at)`
5. Implement contract v1 in Pydantic with validation tests.
6. Implement safe storage helpers: generated names, extension allow-list, path checks.
7. Collect the first 4 benchmark documents; define the labeling format.

**Exit criteria**

- `python app.py` starts and serves the upload page.
- Contract tests pass.
- Upload folder and database initialize automatically.
- `docs/data_contract.md` documents the schema.

---

## 8. Phase 1 — Ingestion and OCR (5 days)

**Goal:** every supported document produces text, word boxes, and confidence through a background job.

1. **Ingestion**
   - Validate extension, MIME type, size, and PDF integrity.
   - Detect a PDF text layer with PyMuPDF.
   - Extract embedded text where adequate; render image pages at 300 DPI.
   - Normalize EXIF orientation and image modes.
2. **Preprocessing (OpenCV)**
   - Deskew via Hough-line angle detection.
   - Denoise (fast non-local means or median).
   - Adaptive threshold for OCR copies; keep the unmodified working image.
3. **OCR adapter**
   - Interface: `extract_page(image) -> PageOcr(text, words, confidence)`.
   - Tesseract via `pytesseract.image_to_data`, PSM 3 default, PSM 6 fallback for sparse pages.
   - Return per-word boxes in source-image coordinates and aggregate confidence.
   - Fail clearly if Tesseract or `eng.traineddata` is missing.
4. **Job runner**
   - Single background worker using a thread pool; job status and progress in SQLite.
   - Per-job error capture; no process crash on a bad document.
5. **UI**
   - Drag-and-drop upload with file list and validation messages.
   - Job page: status, progress, page thumbnails, extracted text, confidence summary.
6. **Tests**
   - Ingestion of PDF with text, scanned PDF, JPG, PNG; invalid and oversized files.
   - Preprocessing determinism on fixture images.
   - OCR adapter test against a clean synthetic page.

**Exit criteria**

- All 10 initial fixtures produce a valid `DocumentResult`.
- Embedded-text PDFs skip OCR and still populate words/text.
- A corrupt file fails gracefully with a readable error.
- `scripts/check_setup.py` reports Tesseract version and configured path.

---

## 9. Phase 2 — Extraction, Manual Schema, Excel (7 days)

**Goal:** the MVP milestone — upload → review → XLSX.

1. **Text clustering utilities**
   - Group words into lines and regions; sort in reading order.
   - Normalize coordinates across page sizes.
2. **Field extraction v0**
   - Pattern library for dates, invoice numbers, totals, names, roll numbers.
   - Label→value pairing using same-line right-side text, then below-label proximity.
   - Canonical field keys with aliases (`Invoice No`, `Invoice Number`, `Bill No`).
   - Confidence = minimum of label and value OCR confidence.
3. **Table extraction v0**
   - Grid-line detection with morphological operations for ruled forms.
   - Cell OCR and header-row detection.
   - Fallback: row clustering for unruled receipts.
   - Manual table-region selection is acceptable if automatic detection fails.
4. **Schema editor**
   - Add, rename, reorder, delete columns.
   - Choose type and source mapping; constants and blanks.
   - Add multiple sheets; choose `record_mode`.
   - Preview the generated rows before export.
   - Save as a named template.
5. **Mapping engine**
   - Build records from fields, table columns, constants, and blank columns.
   - Support `document` and `page` record modes.
   - Preserve source page and bounding box for every mapped value.
6. **Review UI**
   - Editable data grid with type-aware inputs.
   - Confidence highlighting, warnings, and source-page jump.
   - Save edits back to the result JSON.
7. **Validation**
   - Type coercion for integer, decimal, date, boolean, text.
   - Required-column checks; duplicate detection (flag only).
   - IDs kept as text; invalid values reported with row and column.
8. **Excel export**
   - openpyxl workbook with styles, formats, freeze panes, autofilter, column widths.
   - `Review Required` sheet for flagged or low-confidence values.
   - `Source File` and `Source Page` columns.
   - Safe download route; workbook closes cleanly on error.
9. **Template persistence**
   - Save, list, load, and delete reusable schemas.
10. **Verification**
    - Integration tests on all fixtures.
    - Golden-file tests for cell values and types.
    - Manual UX pass.

**Exit criteria (MVP complete)**

- 20/20 benchmark documents export valid XLSX files.
- All IDs remain text with leading zeros intact.
- Dates and numbers are stored as real Excel types with correct formats.
- Low-confidence values are visible and editable.
- Saved template reproduces the same schema on a new document.
- No uploaded file appears in `static/` or is directly addressable.

---

## 10. Phase 3 — Document Intelligence (8 days)

**Goal:** identify common document types and improve extraction.

1. Label document types on the benchmark: `receipt`, `invoice`, `evaluation_sheet`, `prescription`, `form`, `unknown`.
2. Rules baseline using keywords and layout signals; return label, confidence, and `unknown`.
3. TF-IDF + logistic regression classifier trained from labelled samples with class probabilities.
4. Layout detection improvements: headings, key-value regions, checkboxes, repeated rows.
5. Per-type extraction profiles and template matching for recurring layouts.
6. Benchmark harness: CER/WER, classification accuracy/F1, field exact match, table cell accuracy.
7. Gate low-confidence documents to `unknown` and route them to manual schema mode.

**Exit criteria**

- Macro F1 ≥ 0.90 on supported categories with adequate samples.
- `unknown` handling works end to end.
- Field exact-match target ≥ 90% for clean printed receipts.
- Benchmark report generated by `scripts/evaluate.py`.

---

## 11. Phase 4 — AI Schema Suggestions (5 days)

**Goal:** suggest an Excel schema while keeping the user in control.

1. Build a compact field summary: labels, sample values, types, counts, document type. Exclude raw full-page text by default.
2. `SchemaSuggester` interface with implementations:
   - Rule-based fallback (always available offline).
   - Local model adapter (Ollama or llama.cpp HTTP endpoint).
   - Optional hosted provider adapter (disabled by default).
3. Constrained JSON output validated by Pydantic; one retry on invalid output; fallback to rules.
4. UI: suggestion pre-fills the schema editor and is clearly marked as unapproved until the user saves/approves.
5. Save approved suggestions as reusable templates.
6. Measure suggestion acceptance on the benchmark.

**Exit criteria**

- Invalid AI output never reaches the editor.
- Same document works fully offline with the rule-based suggester.
- User approval is mandator12y before export.
- Suggestion acceptance ≥ 70% on the benchmark.

---

## 12. Phase 5 — Online Mode (5 days)

**Goal:** the same workflow with a remote processing adapter.

1. Formalize `ProcessingAdapter.process(file_bytes, filename) -> DocumentResult`.
2. Refactor the local pipeline behind `OfflineAdapter`.
3. Build the remote service (FastAPI) with an identical contract; authenticated token.
4. Implement `RemoteAdapter` with timeouts, size limits, and clear error mapping.
5. Mode switch in settings/UI; health check; explicit offline fallback prompt.
6. Consent notice before upload; retention policy; TLS via reverse proxy; no document logging.
7. Integration test comparing both modes on the same fixture.

**Exit criteria**

- Both modes produce contract-valid results.
- Network failure falls back to offline with user confirmation.
- No upload occurs without explicit consent.
- Remote files expire according to policy.

---

## 13. Phase 6 — Hardening and Deployment (8 days)

1. **Processing**
   - Batch uploads; job list; progress reporting; retry failed jobs.
   - SQLite-backed lightweight queue; one worker by default.
2. **Security**
   - MIME sniffing, filename sanitization, path-traversal tests.
   - Per-job directory isolation; download authorization.
   - No PII in logs; secret management; CSRF protection for state-changing routes.
   - Configurable retention and scheduled cleanup.
3. **Performance**
   - Profile preprocessing and OCR; cache page images.
   - Target: one text page under 10 seconds on reference hardware; document timings.
4. **Packaging**
   - `check_setup.py` and installation docs for Tesseract + `eng.traineddata` on Windows.
   - Optional Docker for the online service.
   - Start script for non-technical users.
5. **Test matrix**
   - Printed clean, rotated, blurred, low-light, multi-page, handwritten.
   - Multi-document jobs and template reuse.
6. **Documentation**
   - User guide, installation guide, architecture, contract, troubleshooting.

**Exit criteria**

- Clean install on a fresh Windows machine works fully offline.
- All tests pass; benchmark report attached to release.
- File cleanup verified; no documents remain after retention period.
- Known limitations documented (handwriting, complex tables).

---

## 14. Schedule

| Week | Phase | Milestone |
|---|---|---|
| 1 | Phase 0 + Phase 1 start | App skeleton, contracts, upload |
| 2 | Phase 1 | OCR pipeline and job UI |
| 3 | Phase 2 | Extraction and manual schema |
| 4 | Phase 2 | Review, validation, Excel → **MVP demo** |
| 5–6 | Phase 3 | Classifier, layout, evaluation report |
| 7 | Phase 4 | AI schema suggestions |
| 8 | Phase 5 | Offline/online switching |
| 9–10 | Phase 6 | Hardening, packaging, release |

Add 15–20% buffer for fixture collection, OCR tuning, and table-detection issues.

---

## 15. Testing Strategy

| Level | Coverage |
|---|---|
| Unit | Contract validation, sanitization, field regexes, mapping, type coercion, Excel formatting |
| Integration | Upload → result; schema → records; records → XLSX; template reuse |
| Golden files | Workbook cell values and types against expected outputs |
| Benchmark | OCR CER/WER, classification F1, field exact match, table cell accuracy |
| Security | MIME/extension mismatch, oversized upload, path traversal, unauthorized download |
| Manual | Review editing, confidence highlighting, source-page navigation, error messages |

**Test commands**

```bash
pytest
pytest --cov=. --cov-report=term-missing
python scripts/evaluate.py --fixtures tests/fixtures
python scripts/check_setup.py
```

**Initial quality targets**

| Metric | Target |
|---|---|
| XLSX opens without errors | 100% |
| IDs preserved as text | 100% |
| Field exact match, clean printed receipts | ≥ 90% |
| Table cell accuracy, ruled evaluation sheets | ≥ 85% |
| Classification macro F1 (Phase 3) | ≥ 0.90 |
| One-page OCR time (reference hardware) | < 10 s |
| Documents failing gracefully | 100% |

Measure the baseline first, then refine targets.

---

## 16. Security and Privacy

- Offline by default; no network calls during offline processing.
- Explicit consent before any online upload.
- Uploaded documents stored outside `static/`; served only through authorized routes.
- Generated file names; original names kept only in metadata.
- Configurable retention with scheduled deletion.
- No extracted personal data in logs; errors reference job IDs only.
- Development and tests use synthetic or anonymized documents.
- Secrets from environment variables, never committed.
- Restrict supported file sizes; reject malformed PDFs and images.

---

## 17. Installation and Configuration

### Requirements

```text
flask
pymupdf
pillow
opencv-python-headless
numpy
pytesseract
pydantic
pydantic-settings
pandas
openpyxl
python-dateutil
python-magic-bin ; sys_platform == "win32"
```

Development: `pytest`, `pytest-cov`, `ruff`.

Later phases: `scikit-learn`, `joblib` (Phase 3); `httpx` (Phases 4–5); `fastapi`, `uvicorn` (remote service).

### Environment (`.env.example`)

```text
SECRET_KEY=change-me
APP_MODE=offline
DATA_DIR=./data
TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
OCR_DPI=300
MAX_UPLOAD_MB=50
RETENTION_HOURS=24
LOW_CONFIDENCE_THRESHOLD=0.75
```

### Windows setup notes

1. Install Tesseract (UB Mannheim Windows build) with the English language data.
2. Set `TESSERACT_CMD` if it is not on `PATH`.
3. Run `python scripts/check_setup.py` to verify.
4. Create the virtual environment, install requirements, run `python app.py`.

---

## 18. Risks and Mitigations

| Risk | Mitigation |
|---|---|
| Tesseract accuracy below expectations | Benchmark early; keep OCR adapter swappable; add PaddleOCR later if needed |
| Handwriting misread | Do not promise accuracy; always require review; benchmark separately |
| Table detection fails on unruled forms | Grid-line detection first, clustering fallback, manual region selection |
| Varied layouts per document type | Per-type extraction profiles and saved templates |
| PDF rendering produces poor images | 300 DPI default, configurable; test with real scans |
| Windows Tesseract path issues | `check_setup.py`, explicit config, installation guide |
| Low-quality scans | Preprocessing plus confidence flags and source preview |
| Excel corrupts IDs/dates | Explicit cell types and text formats; golden tests |
| Slow processing on long PDFs | Background jobs, progress reporting, page caching, batch limits |
| Sensitive data exposure | Offline default, access-controlled storage, cleanup, no PII logging |
| AI schema output invalid | Strict JSON validation, retry, rule-based fallback, user approval |
| Contract drift | Versioned schema and contract tests in CI |

---

## 19. Definition of Done (MVP)

- [ ] User can upload PDF, JPG, or PNG from a local web page.
- [ ] Embedded PDF text is used when present; scanned pages are OCR'd.
- [ ] Extracted words retain page, bounding box, and confidence.
- [ ] User can define columns, types, mappings, and sheets.
- [ ] User can review and correct values with confidence highlighting.
- [ ] Validation catches invalid types and missing required values.
- [ ] Export creates a valid, formatted XLSX with review sheet and source columns.
- [ ] IDs remain text; dates and numbers use correct Excel types.
- [ ] Templates can be saved and reused.
- [ ] Uploads and exports are not publicly addressable.
- [ ] Installation docs allow a clean offline setup on Windows.
- [ ] All unit and integration tests pass.

---

## 20. First Five Working Days

| Day | Work |
|---|---|
| 1 | Repository, dependencies, config, Flask skeleton, blueprint stubs |
| 2 | Contract v1, Pydantic models, contract tests, storage helpers, SQLite |
| 3 | Upload route, validation, PDF rendering, job runner, fixtures |
| 4 | Preprocessing, Tesseract adapter, health check script |
| 5 | Processing UI, integration test on 5 fixtures, tag `v0.1-foundation` |

---

## 21. Open Decisions

1. Exact priority fields for receipts/invoices and evaluation sheets.
2. Default `record_mode` per document type.
3. Excel template conventions (extra metadata, column order).
4. Whether MVP multi-upload exports one workbook per file or a ZIP (planned: one per file; ZIP in Phase 6).
5. Whether AI suggestions use Ollama, llama.cpp, or another local runtime.
6. Remote hosting target for online mode.
7. Future language expansion (e.g., Devanagari) and its OCR requirements.

---

## Appendix A — Core Interfaces

```python
class ProcessingAdapter(Protocol):
    def process(self, file_bytes: bytes, file_name: str) -> DocumentResult: ...

class OcrEngine(Protocol):
    def extract_page(self, image, page_number: int) -> PageResult: ...

class FieldExtractor(Protocol):
    def extract(self, page: PageResult) -> list[Field]: ...

class TableExtractor(Protocol):
    def extract(self, page: PageResult, image) -> list[Table]: ...

class SchemaSuggester(Protocol):
    def suggest(self, result: DocumentResult) -> OutputSchema | None: ...
```

## Appendix B — Job States

`queued → processing → review → exported`  
`failed` for errors; `expired` after cleanup.

## Appendix C — Key Configuration Defaults

| Setting | Default |
|---|---|
| OCR DPI | 300 |
| Low-confidence threshold | 0.75 |
| Max upload size | 50 MB |
| Retention | 24 hours |
| Review sheet | enabled |
| Source columns | enabled |
| Record mode | document (per document type in Phase 3) |
