# DocuSheet — Document to Excel

offline-first document processing app. This repository currently contains **Phase 2 complete** and **Phase 3 code-complete**: the versioned contracts, local ingestion → preprocessing → OCR pipeline, field/table extraction, review workspace, schema editing, validation, XLSX export, reusable templates, a deterministic document-type rules baseline, per-type extraction profiles, template matching, a labelling workflow, an evaluation harness and a gated classifier training path.

Statistical classification is intentionally not trained yet. The labelled dataset has fewer than the required 30 verified samples per content type, so every class is reported as unsupported, the training script refuses to run, and no F1 target is claimed as met.

## Phase 2 status

**Working**

- Upload via drag-and-drop or file picker, up to 10 files per request and 50 MB per request by default
- File validation: extension, MIME sniffing, empty/oversized files, PDF integrity, encrypted PDFs, page-count limits
- PDF text-layer detection with embedded-text extraction (no OCR needed for digital PDFs)
- 300 DPI PDF page rendering, EXIF orientation normalization and image mode handling
- OpenCV deskew (Hough lines), median denoise and adaptive thresholding
- OCRia-nano-1 handwriting/printed-text OCR through LiteParse, with word boxes and confidence
- Tesseract OCR with PSM 3 and PSM 6 fallback as the automatic OCR fallback
- Single background worker with SQLite progress/error capture and restart recovery
- Live processing page that polls progress and reloads into the review workspace
- Page previews, thumbnail strip, per-page text tabs, word counts and confidence summaries
- Label/value field extraction with aliases, pattern fallbacks and below-label proximity
- Ruled-table detection plus an unruled row-clustering fallback that recovers multi-word headers above the first data row
- Suggested output schema and a review workspace with editable fields, table cells and source highlighting
- Schema editor for sheet names, record modes, column order, types, sources, constants and required flags
- Type validation for text, integer, decimal, date and boolean values; duplicate and low-confidence warnings
- Formatted XLSX export with typed cells, freeze panes, autofilters, source columns and a `Review Required` sheet
- Named template create/list/load/delete, stored locally in SQLite
- `GET /api/jobs` with date filter and search; Stats counts from the jobs table
- CSRF protection on mutating requests, path traversal checks, private file serving
- Self-hosted Outfit variable font and inline SVG icon sprite — no CDN calls
- Responsive design: floating bottom nav under 1024px, left rail at 1024px and up

**Not implemented yet (by phase)**

- Trained classifier (waiting on verified samples), AI suggestions, online mode (Phase 4+)
- Additional heading/checkbox layout detection beyond the current field, table, key-value and repeated-row handling (Phase 3+, not required for the current fixtures)

## Phase 3 status

**Working**

- Deterministic rules baseline for `receipt`, `invoice`, `evaluation_sheet`, `prescription`, `form` and `unknown`
- Keyword plus table-header signals; conflicting or low-confidence documents are gated to `unknown`
- Document-type badge on the job and review pages, including confidence for known types
- Per-type extraction profiles keep the fields that matter for the detected type; `unknown` keeps every extracted field for manual mapping
- Saved templates are ranked against the current document's fields and table headers; the review page lists matching templates first as suggestions only
- Unknown types show a manual-schema notice but remain fully reviewable and exportable
- `labels/documents.jsonl` JSON Lines format with a labelling CLI
- Evaluation report with classification accuracy/confusion/F1, field exact match, CER/WER and table cell accuracy
- Support gate: 30 verified samples per content type, 20 verified `unknown` samples; under-sampled classes are never marked supported
- Gated training path (`services/classifier.py`, `scripts/train_classifier.py`) for TF-IDF + logistic regression; it refuses to run until the gate is met
- Settings shows the classifier status and the verified-label count
- 10 synthetic benchmark documents carry provisional labels; they are **not** formal ground truth

**Blocked**

- Statistical classifier training: no content type has 30 verified samples, so `scripts/train_classifier.py` exits with code 2 and writes no model
- Classification macro F1 and receipt field exact-match exit targets: not measurable yet
- Profile tuning against real-world layouts: code-complete, but needs verified examples before changing the defaults

The rules baseline is active by default. A model is used only when `CLASSIFIER_MODEL_PATH` points to a trained bundle; otherwise the app stays on the deterministic path. Current provisional fixture agreement is 10/10 under the rules baseline. That is a smoke-test result on 10 synthetic documents, not a validated accuracy or F1 score. Full details are printed by `python scripts/evaluate.py`.

## Run

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
lit models pull ocria-nano
copy .env.example .env
python app.py
```

Open <http://127.0.0.1:5000>.

`lit models pull ocria-nano` is a one-time download of the optional handwriting
model (about 78 MB). After that, OCR is fully local. `OCR_BACKEND=auto` in
`.env` uses OCRia-nano-1 when LiteParse and the model are installed, and falls
back to Tesseract otherwise. Set `OCR_BACKEND=ocria-nano` to require the model,
or `OCR_BACKEND=tesseract` for the old printed-text-only behaviour.

Tesseract is still recommended as the fallback for scanned images and scanned
PDFs. If `tesseract` is not on `PATH`, set `TESSERACT_CMD` in `.env`, for example:

```dotenv
TESSERACT_CMD=C:\Users\User\AppData\Local\Programs\Tesseract-OCR\tesseract.exe
```

`python scripts/check_setup.py` reports the detected Tesseract version, executable path and English language data, plus OCRia-nano model availability. Digital PDFs with an embedded text layer work without either OCR engine.

The Phase 0 demo rows have been removed. The workspace starts empty; every item in the list is now produced by the real pipeline.

## UI preview

| Home desktop | Home mobile |
|---|---|
| ![Home desktop](docs/screenshots/home-desktop.png) | ![Home mobile](docs/screenshots/home-mobile.png) |

Additional screens: [Job workspace desktop](docs/screenshots/job-desktop.png), [Job workspace mobile](docs/screenshots/job-mobile.png), [Review workspace desktop](docs/screenshots/review-desktop.png), [Review workspace mobile](docs/screenshots/review-mobile.png), [Stats](docs/screenshots/stats-desktop.png), [Templates](docs/screenshots/templates-desktop.png), [Settings](docs/screenshots/settings-desktop.png), [Health check](docs/screenshots/health-mobile.png). Phase 3 adds [invoice review](docs/screenshots/phase3-invoice-desktop.png), [unknown review](docs/screenshots/phase3-unknown-desktop.png) and [unknown mobile](docs/screenshots/phase3-unknown-mobile.png).

The screenshots were captured with two synthetic fixtures uploaded through the real pipeline; the checked-in database starts empty. UI checks ran headlessly at 1440px and 390px: two-file upload, live processing, embedded-text and OCR result pages, page thumbnails, a rejected damaged PDF, no console errors and no horizontal page overflow at 390px.

## Test

```bash
python -m pytest
python scripts/check_setup.py
python scripts/evaluate.py
python scripts/label_documents.py --list
python scripts/train_classifier.py
```

- `python scripts/make_fixtures.py` writes the 10 synthetic benchmark files to `fixtures/`.
- `python scripts/benchmark_fixtures.py` runs all 10 through ingestion, field/table extraction, classification, validation and XLSX export, then verifies each workbook opens.
- `python scripts/evaluate.py` scores the rules baseline against the labels and writes `data/reports/phase3-evaluation.json`. It marks under-sampled classes as unsupported instead of printing a target as met.
- `python scripts/train_classifier.py` checks the verified-sample gate before importing scikit-learn. With the current dataset it prints the missing counts and exits with code 2; no model is written.
- `python scripts/label_documents.py --list` shows verified/total counts and unlabelled fixture files. Add labels with `python scripts/label_documents.py fixtures/name.png --label invoice`; use `--verified` only after checking the document.
- `python scripts/ui_check_phase1.py` drives Chrome headlessly through upload, processing, review, OCR text, page images and a rejected corrupt PDF at 1440px and 390px. The app must be running on port 5000.
- `python scripts/ui_check_phase2.py` starts its own temporary server and drives Chrome through review, field editing, source highlighting, schema saving, template creation, suggested-template matching, XLSX download and the mobile layout. It writes the review screenshots.
- `python scripts/ui_check_phase3.py` starts its own server and checks the invoice type badge, unknown routing, manual schema fallback, export and mobile layout.
- Phase 2 tests cover field and table extraction, schema generation, document/page mapping, validation, XLSX cell types and formats, review/schema APIs, exports, template CRUD and an embedded-PDF pipeline that runs ingestion → extraction → validation → workbook.
- Phase 3 tests cover type rules, unknown gating, per-type profiles, template matching, label-file validation, support counts, the classifier gate and the classification/field/text/table metric calculations.

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/documents` | Upload one or more files and queue jobs |
| `GET` | `/api/jobs` | List jobs; `date=YYYY-MM-DD` and `search=` filters |
| `GET` | `/api/jobs/<id>` | Status, progress, stage and result availability |
| `GET` | `/api/jobs/<id>/result` | Versioned `DocumentResult` JSON |
| `GET` | `/api/jobs/<id>/pages/<n>` | Rendered page PNG (`?thumb=1` for thumbnail) |
| `PUT` | `/api/jobs/<id>/records` | Save corrected field and table-cell values |
| `GET` | `/api/jobs/<id>/validate` | Validate the current schema and return preview rows |
| `POST` | `/api/jobs/<id>/schema` | Save the output schema |
| `GET` | `/api/jobs/<id>/export.xlsx` | Download the generated workbook |
| `GET` | `/api/jobs/<id>/templates/match` | Rank saved templates against the result's fields and tables |
| `GET` | `/api/templates` | List saved schema templates |
| `POST` | `/api/templates` | Save a named schema template |
| `DELETE` | `/api/templates/<id>` | Delete a template |
| `GET` | `/api/health` | Database, storage, font, Tesseract and handwriting-OCR checks |

Uploaded source files live under `data/uploads/<job_id>/`, page images under `data/pages/<job_id>/`, results under `data/results/`, and workbooks under `data/exports/`. They are served only through the authorized job routes.

`GET /api/jobs/<id>/result` returns the versioned result including `document_type.label` and `document_type.confidence`. Low-confidence or conflicting classifications return `unknown` with confidence `0.0`; the document still flows through the normal review and export routes.

## Project notes

- `ui-reference.jpg` was referenced in the build prompt but was not present in the project folder. The UI follows the supplied colour tokens, spacing, radius, typography, bento layout and navigation rules, including the Phase 3 type badges.
- The environment has Python 3.10.11; the implementation plan suggested 3.11+. The code is compatible with 3.10.
- All generated fonts, icons, CSS and JavaScript are bundled locally. No runtime network requests are made.
- LiteParse/OCRia-nano runs locally after the one-time model pull. The weights are not distributed with this repository and remain under the model's own license in the LiteParse model cache.
- `DocumentResult` contract v1 is unchanged. The existing `document_type` object is now populated by the rules baseline. Page-level OCR metadata (engine, PSM, skew angle, preprocessing steps) stays in a sidecar `*.meta.json` so the versioned contract remains strict.
- Extracted fields and tables are written into `PageResult`; the suggested Excel structure lives in `DocumentResult.proposed_schema`. Raw OCR values remain in the result JSON after a manual correction.
- Per-type profiles filter extracted fields after classification. `unknown` keeps everything so manual schema mode has the full result. Profiles are declared in `services/profiles.py`.
- Saved templates are scored by source coverage in `services/template_matching.py`. Matching is a suggestion; the user still chooses a template and saves the schema.
- Workbook generation uses openpyxl with real date/number cell types, explicit text formatting for identifiers, confidence highlighting and cell comments. The provider makes no network calls.
- Type detection is a deterministic rules baseline by default. A trained bundle is used only when `CLASSIFIER_MODEL_PATH` is set; load failures fall back to the rules baseline. The app never sends document text to a network service.
- `scripts/train_classifier.py` refuses to train until every content type has 30 verified labels and `unknown` has 20. Install `scikit-learn` and `joblib` only when the gate is met.
- Labelled samples must be synthetic or anonymized. `labels/README.md` documents the format, privacy rules and the 30/20 verified-sample gate.
