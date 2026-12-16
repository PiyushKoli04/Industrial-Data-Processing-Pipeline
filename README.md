# DocuSheet — Document to Excel

An offline-first document processing app. This repository currently contains **Phase 2 complete**, **Phase 3 code-complete**, **Phase 4 code-complete**, **Phase 5 code-complete** and **Phase 6 code-complete with remaining acceptance items pending**: the versioned contracts, local ingestion → preprocessing → OCR pipeline, field/table extraction, review workspace, schema editing, validation, XLSX export, reusable templates, a deterministic document-type rules baseline, per-type extraction profiles, template matching, a labelling workflow, an evaluation harness, a gated classifier training path, offline-first AI schema suggestions with mandatory approval, an opt-in online processing mode with explicit per-upload consent and offline fallback, plus local retention cleanup, failed-job retry, generated on-disk upload names, fail-closed public authentication, a 20-document synthetic smoke matrix, benchmark reporting, a Windows start script and the documentation set.

Statistical classification is intentionally not trained yet. The labelled dataset has fewer than the required 30 verified samples per content type, so every class is reported as unsupported, the training script refuses to run, and no F1 target is claimed as met.

Schema suggestions use deterministic offline rules by default. A local OpenAI-compatible model can be enabled explicitly; the hosted adapter stays disabled unless configured. A suggestion never reaches the schema editor as approved data: the user must save it first.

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
- Local retention cleanup: jobs older than `RETENTION_HOURS` are marked `expired` and their upload, page, result and export files are removed
- Failed-job retry from the job page and `POST /api/jobs/<id>/retry`, reusing the stored upload and original processing mode
- Generated on-disk upload names (`source.<ext>`); the sanitized original name is metadata only
- `GET /api/jobs` with date filter and search; Stats counts from the jobs table
- CSRF protection on mutating requests, path traversal checks, private file serving
- Self-hosted Outfit variable font and inline SVG icon sprite — no CDN calls
- Responsive design: floating bottom nav under 1024px, left rail at 1024px and up

**Not implemented yet (by phase)**

- Trained classifier (waiting on verified samples) (Phase 3 gate not met)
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
- 20 synthetic benchmark documents exist; 10 carry provisional labels and are **not** formal ground truth

**Blocked**

- Statistical classifier training: no content type has 30 verified samples, so `scripts/train_classifier.py` exits with code 2 and writes no model
- Classification macro F1 and receipt field exact-match exit targets: not measurable yet
- Profile tuning against real-world layouts: code-complete, but needs verified examples before changing the defaults

The rules baseline is active by default. A model is used only when `CLASSIFIER_MODEL_PATH` points to a trained bundle; otherwise the app stays on the deterministic path. The 20-fixture smoke matrix includes 10 provisionally labelled documents, and those 10 agree 10/10 with the rules baseline. That is a smoke-test result on synthetic documents, not a validated accuracy or F1 score. Full details are printed by `python scripts/evaluate.py`.

## Phase 4 status

**Working**

- Compact schema summary sent to a suggester: document type, page count, field keys/labels/types/counts, up to three truncated samples, table headers/row counts and sample rows
- Raw full-page text, character offsets, bounding boxes, confidences and file names are excluded by default; `SCHEMA_SUGGESTION_INCLUDE_TEXT=true` is required to include a bounded text excerpt
- `RuleBasedSchemaSuggester` wraps the deterministic schema builder and works fully offline
- `LocalSchemaSuggester` uses one OpenAI-compatible `/v1/chat/completions` endpoint, so the same adapter works with Ollama and llama.cpp
- `HostedSchemaSuggester` is opt-in: it is never contacted unless `SCHEMA_SUGGESTER=hosted` and `HOSTED_LLM_ENABLED=true`
- Model output is parsed as strict JSON and validated with Pydantic; invented fields, unknown table headers, constant sources, duplicate mapped sources and oversized schemas are rejected
- One retry is allowed with the validation error; a second failure falls back to the rules suggestion and records the reason
- Suggestions are written to `data/results/<job_id>.suggestion.json`; `DocumentResult.proposed_schema` stays empty until approval
- The review workspace pre-fills a suggestion with a **Not approved** banner and only unlocks export after **Save & approve schema**
- Approval records whether the saved schema matched the suggestion or was edited; saving a template also approves the schema first
- Health and Settings report whether rules, a local model or a hosted model is active
- The evaluation harness reports suggestion validity, accepted-as-is rate, column precision/recall, type agreement and rules fallbacks

**Benchmark (provisional)**

On the 10 provisionally labelled fixtures, the rules suggester produced a valid
schema for all 9 documents with mapped sources and was accepted as-is for 8/9
(88.9%) against the provisional expected schemas in `labels/documents.jsonl`.
The single rejection is `receipt.jpg`, where the title word `JPG` is extracted
as an invoice number and the extra mapped column correctly prevents as-is
acceptance. `rotated_scan.png` has no mapped sources and is excluded from this
metric. The other 10 fixtures exercise blur, low light, handwriting, multi-page,
rotation, dense tables, faint print, noise and template reuse but do not yet
have labels. This is a smoke-test result on synthetic documents, not verified
ground truth, so the Phase 4 acceptance target remains pending until the labels
are verified.

**Limitations**

- The expected schema columns in `labels/documents.jsonl` are provisional, like the Phase 3 labels. Suggestion acceptance is reported as provisional until those labels are verified.
- No local or hosted model is bundled. The default path is rules only, and a missing model falls back to rules.
- The hosted adapter is disabled by default and must be configured explicitly; the app never enables it on its own.

## Phase 5 status

**Working**

- Formal `ProcessingAdapter` protocol, `AdapterHealth` and a small error hierarchy shared by both modes
- The local ingestion → OCR → extraction pipeline now lives in `OfflineAdapter`; existing results are unchanged
- `RemoteAdapter` validates the returned `DocumentResult` contract, maps network/auth/size/timeout/server errors and enforces the remote size limit before sending
- FastAPI service with `POST /v1/process` and authenticated `GET /v1/health`, bearer-token auth using a constant-time comparison, and no unauthenticated processing route
- The remote service reuses `OfflineAdapter`, so offline and online results share the same contract and extraction behaviour
- Processing mode is persisted in SQLite and switchable in Settings; `APP_MODE` is only the initial default
- Online uploads require a per-upload consent checkbox; the server rejects online uploads without it and records `consent_at`
- A remote failure leaves the job `failed` with `fallback_available=1`; the user must explicitly request offline fallback, which requeues the stored upload locally
- Remote retention defaults to `0`, deleting each upload immediately after processing; a positive window keeps only the source upload and is swept
- Remote logs exclude document names, contents, tokens and results; the service exposes no docs/OpenAPI routes and sends no-store headers
- Online jobs clearly explain that source page images are not stored because the contract has no image field
- Integration test starts the service on loopback and compares offline versus remote results on the same fixture

**Hosting**

The remote service is host-agnostic. It binds to loopback by default and is
documented for HTTPS termination by a reverse proxy; no deployment files are
included. See [docs/online_mode.md](docs/online_mode.md).

**Limitations**

- Online jobs cannot show source page previews; the shared contract carries text, words, fields and tables only.
- The remote service does not queue or persist results; the local app remains the system of record.
- TLS and certificate management are the operator's responsibility at the deployment target.

## Phase 6 status

**Working**

- Local retention cleanup runs at startup and every `CLEANUP_INTERVAL_MINUTES`; jobs older than `RETENTION_HOURS` are marked `expired` and their upload, page, result, suggestion and export files are removed. Templates and the database are kept. `RETENTION_HOURS=0` disables cleanup.
- Failed jobs can be retried from the job page or `POST /api/jobs/<id>/retry`. Retry reuses the stored upload in the job's existing processing mode; the online-to-offline fallback remains a separate explicit action.
- Uploads are stored as `data/uploads/<job_id>/source.<ext>`. The sanitized original name is kept only in the `jobs.file_name` column, and older rows fall back to it safely.
- Render deployments fail closed: when `RENDER` is set and `SITE_PASSWORD` is empty, app creation raises a clear error instead of exposing an unauthenticated upload site.
- The synthetic smoke matrix is now 20 documents: clean print, scanned, embedded text, mixed pages, multipage, rotated, blurred, low-light, handwriting-style, faint, noisy, dense ruled table and a template-reuse pair.
- `scripts/benchmark_fixtures.py` writes per-fixture timings, engines, counts, warnings and status to `data/reports/phase2-benchmark.json`. A checked-in snapshot is in [docs/benchmark_report.md](docs/benchmark_report.md). It is synthetic evidence, not a verified accuracy benchmark.
- `start.bat` creates the virtual environment, installs dependencies, runs `scripts/check_setup.py`, starts the app and opens the browser.
- Documentation covers installation, architecture, the data contract, the user guide, troubleshooting and known limitations. A golden XLSX fixture test, a multi-document upload test and a template-reuse test were added.

**Pending acceptance**

- A clean installation on a fresh Windows machine was not executed in this environment; `start.bat` is written for that flow but the acceptance run is still required.
- The under-10-seconds-per-page target is not asserted. The benchmark records observed timings, which depend on hardware and OCR engine.
- The benchmark report is generated under `data/reports/`, which is ignored by git. A snapshot of the latest synthetic run is checked in at `docs/benchmark_report.md`; the JSON stays a release artifact.

## Deploy on Render

A Docker-based Render Blueprint is included (`Dockerfile`, `serve.py`,
`render.yaml`). It runs the app with Waitress behind Render's HTTPS, bakes in
the OCRia-nano handwriting model plus Tesseract, and requires HTTP Basic auth
via `SITE_PASSWORD`; the service refuses to start when that value is missing.
See [docs/deploy_render.md](docs/deploy_render.md) for the step-by-step guide,
persistent-disk setup and free-plan limits.

## Documentation

- [Installation](docs/installation.md): requirements, Windows one-click start, manual setup, configuration and data layout.
- [User guide](docs/user_guide.md): upload, review, schema editing, export, templates, retention and Connected mode.
- [Architecture](docs/architecture.md): request flow, modules, adapters, storage, security and tests.
- [Data contract](docs/data_contract.md): `DocumentResult` v1, `OutputSchema`, Excel rules and sidecar files.
- [Troubleshooting](docs/troubleshooting.md): startup, OCR, upload, export, expired jobs, slow processing and logs.
- [Known limitations](docs/known_limitations.md): accuracy, classification, scale, data and packaging limits.
- [Synthetic benchmark report](docs/benchmark_report.md): latest smoke-run timings and warnings, with the not-verified caveat.
- [Online mode](docs/online_mode.md): remote service, consent and fallback.
- [Deploy on Render](docs/deploy_render.md): Blueprint, required auth, persistent disk and free-plan limits.

## Run

On Windows, double-click `start.bat` to create the environment, install
dependencies, run the setup check and open the app.

Manual setup:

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
`.env` runs Tesseract first for confident printed text and switches to
OCRia-nano-1 for handwriting or uncertain pages (confidence below
`OCR_FAST_CONFIDENCE`, default `0.93`). Set `OCR_BACKEND=ocria-nano` to require
the model for every page, or `OCR_BACKEND=tesseract` for the old
printed-text-only behaviour.

Tesseract is still recommended as the fallback for scanned images and scanned
PDFs. If `tesseract` is not on `PATH`, set `TESSERACT_CMD` in `.env`, for example:

```dotenv
TESSERACT_CMD=C:\Users\User\AppData\Local\Programs\Tesseract-OCR\tesseract.exe
```

`python scripts/check_setup.py` reports the detected Tesseract version, executable path and English language data, plus OCRia-nano model availability. Digital PDFs with an embedded text layer work without either OCR engine.

Schema suggestions use rules by default. To try a local model, start Ollama or a llama.cpp server and set:

```dotenv
SCHEMA_SUGGESTER=local
LOCAL_LLM_BASE_URL=http://127.0.0.1:11434/v1
LOCAL_LLM_MODEL=llama3.1:8b
LOCAL_LLM_TIMEOUT=45
```

If the endpoint is missing or returns invalid output, the job still finishes with a rules suggestion and records the fallback reason. A hosted model is never used unless `HOSTED_LLM_ENABLED=true` and `SCHEMA_SUGGESTER=hosted` are both set.

The Phase 0 demo rows have been removed. The workspace starts empty; every item in the list is now produced by the real pipeline.

## UI preview

| Home desktop | Home mobile |
|---|---|
| ![Home desktop](docs/screenshots/home-desktop.png) | ![Home mobile](docs/screenshots/home-mobile.png) |

Additional screens: [Job workspace desktop](docs/screenshots/job-desktop.png), [Job workspace mobile](docs/screenshots/job-mobile.png), [Review workspace desktop](docs/screenshots/review-desktop.png), [Review workspace mobile](docs/screenshots/review-mobile.png), [Stats](docs/screenshots/stats-desktop.png), [Templates](docs/screenshots/templates-desktop.png), [Settings](docs/screenshots/settings-desktop.png), [Health check](docs/screenshots/health-mobile.png). Phase 3 adds [invoice review](docs/screenshots/phase3-invoice-desktop.png), [unknown review](docs/screenshots/phase3-unknown-desktop.png) and [unknown mobile](docs/screenshots/phase3-unknown-mobile.png). Phase 4 adds [suggested schema](docs/screenshots/phase4-review-suggested.png), [approved schema](docs/screenshots/phase4-review-approved.png), [mobile review](docs/screenshots/phase4-review-mobile.png) and [settings status](docs/screenshots/phase4-settings.png).

The screenshots were captured with two synthetic fixtures uploaded through the real pipeline; the checked-in database starts empty. UI checks ran headlessly at 1440px and 390px: two-file upload, live processing, embedded-text and OCR result pages, page thumbnails, a rejected damaged PDF, no console errors and no horizontal page overflow at 390px.

## Test

```bash
python -m pytest
python scripts/check_setup.py
python scripts/evaluate.py
python scripts/label_documents.py --list
python scripts/train_classifier.py
```

- `python scripts/make_fixtures.py` writes the 20 synthetic benchmark files to `fixtures/`.
- `python scripts/benchmark_fixtures.py` runs all 20 through ingestion, field/table extraction, classification, validation and XLSX export, verifies each workbook opens, prints per-file timings and writes `data/reports/phase2-benchmark.json`.
- `python scripts/evaluate.py` scores the rules baseline against the labels and writes `data/reports/phase3-evaluation.json`. It marks under-sampled classes as unsupported instead of printing a target as met. Add `--suggester rules|local|hosted` and `--report data/reports/phase4.json` to benchmark schema suggestions.
- `python scripts/train_classifier.py` checks the verified-sample gate before importing scikit-learn. With the current dataset it prints the missing counts and exits with code 2; no model is written.
- `python scripts/label_documents.py --list` shows verified/total counts and unlabelled fixture files. Add labels with `python scripts/label_documents.py fixtures/name.png --label invoice`; use `--verified` only after checking the document.
- `python scripts/ui_check_phase1.py` drives Chrome headlessly through upload, processing, review, OCR text, page images and a rejected corrupt PDF at 1440px and 390px. The app must be running on port 5000.
- `python scripts/ui_check_phase2.py` starts its own temporary server and drives Chrome through review, field editing, source highlighting, schema saving, template creation, suggested-template matching, XLSX download and the mobile layout. It writes the review screenshots.
- `python scripts/ui_check_phase3.py` starts its own server and checks the invoice type badge, unknown routing, manual schema fallback, export and mobile layout.
- `python scripts/ui_check_phase4.py` starts its own server and checks the unapproved suggestion banner, pre-filled columns, approval metadata, export, template reuse, Settings status and mobile layout.
- The UI checks need `pip install playwright` and Google Chrome. They launch the installed Chrome channel and do not download a Playwright browser.
- Phase 2 tests cover field and table extraction, schema generation, document/page mapping, validation, XLSX cell types and formats, review/schema APIs, exports, template CRUD and an embedded-PDF pipeline that runs ingestion → extraction → validation → workbook.
- Phase 3 tests cover type rules, unknown gating, per-type profiles, template matching, label-file validation, support counts, the classifier gate and the classification/field/text/table metric calculations.
- Phase 4 tests cover summary privacy, rules fallback, invalid JSON and one-retry behaviour, invented fields/constants/duplicate sources, hosted-disabled safety, sidecar storage, approval gating, export `409`/`200`, edited-vs-as-is metadata and the offline suggestion → approval → XLSX path.
- Phase 6 tests cover retention cleanup (old/recent/sample/disabled/invalid-id), failed-job retry (success, wrong status, missing upload, mode preservation), fail-closed Render auth, generated on-disk upload names, multi-document uploads, template reuse on a second document, the golden workbook output and the benchmark report summary.

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/documents` | Upload one or more files and queue jobs |
| `GET` | `/api/jobs` | List jobs; `date=YYYY-MM-DD` and `search=` filters |
| `GET` | `/api/jobs/<id>` | Status, progress, stage and result availability |
| `GET` | `/api/jobs/<id>/result` | Versioned `DocumentResult` JSON |
| `GET` | `/api/jobs/<id>/pages/<n>` | Rendered page PNG (`?thumb=1` for thumbnail) |
| `PUT` | `/api/jobs/<id>/records` | Save corrected field and table-cell values |
| `GET` | `/api/jobs/<id>/validate` | Validate the approved schema and return preview rows, the pending suggestion and `schema_status` |
| `POST` | `/api/jobs/<id>/schema` | Approve/save the output schema; records suggestion approval metadata |
| `GET` | `/api/jobs/<id>/export.xlsx` | Download the generated workbook; returns `409` until a schema is approved |
| `POST` | `/api/jobs/<id>/retry` | Retry a failed job with its stored upload in the same processing mode |
| `GET` | `/api/jobs/<id>/templates/match` | Rank saved templates against the result's fields and tables |
| `GET` | `/api/templates` | List saved schema templates |
| `POST` | `/api/templates` | Save a named schema template |
| `DELETE` | `/api/templates/<id>` | Delete a template |
| `GET` | `/api/health` | Database, storage, font, Tesseract, handwriting-OCR and schema-suggester checks |

Uploaded source files live under `data/uploads/<job_id>/` as generated `source.<ext>` names, page images under `data/pages/<job_id>/`, results under `data/results/`, and workbooks under `data/exports/`. They are served only through the authorized job routes. The original file name is stored in the database as metadata, not used as a path.

`GET /api/jobs/<id>/result` returns the versioned result including `document_type.label` and `document_type.confidence`. Low-confidence or conflicting classifications return `unknown` with confidence `0.0`; the document still flows through the normal review and export routes.

## Project notes

- `ui-reference.jpg` was referenced in the build prompt but was not present in the project folder. The UI follows the supplied colour tokens, spacing, radius, typography, bento layout and navigation rules, including the Phase 3 type badges.
- The environment has Python 3.10.11; the implementation plan suggested 3.11+. The code is compatible with 3.10.
- All generated fonts, icons, CSS and JavaScript are bundled locally. Runtime network requests are off by default: rules suggestions, type detection and OCR run offline, and a local/hosted model is used only when explicitly configured.
- LiteParse/OCRia-nano runs locally after the one-time model pull. The weights are not distributed with this repository and remain under the model's own license in the LiteParse model cache.
- `DocumentResult` contract v1 is unchanged. The existing `document_type` object is now populated by the rules baseline. Page-level OCR metadata (engine, PSM, skew angle, preprocessing steps) and the unapproved schema suggestion live in sidecar `*.meta.json` / `*.suggestion.json` files so the versioned contract remains strict.
- Extracted fields and tables are written into `PageResult`; the **approved** Excel structure lives in `DocumentResult.proposed_schema`. Suggestions are separate sidecar records and cannot be exported until the user saves the schema.
- Per-type profiles filter extracted fields after classification. `unknown` keeps everything so manual schema mode has the full result. Profiles are declared in `services/profiles.py`.
- Saved templates are scored by source coverage in `services/template_matching.py`. Matching is a suggestion; the user still chooses a template and saves the schema.
- Workbook generation uses openpyxl with real date/number cell types, explicit text formatting for identifiers, confidence highlighting and cell comments.
- Type detection is a deterministic rules baseline by default. A trained bundle is used only when `CLASSIFIER_MODEL_PATH` is set; load failures fall back to the rules baseline.
- Schema suggestions are generated after extraction and profiling. The compact summary excludes raw page text by default; `SCHEMA_SUGGESTION_INCLUDE_TEXT` must be enabled explicitly before any text excerpt is sent to a model.
- The local model adapter expects an OpenAI-compatible endpoint (`LOCAL_LLM_BASE_URL`, `LOCAL_LLM_MODEL`). It works with Ollama's `/v1` compatibility layer and llama.cpp server. The hosted adapter additionally requires `HOSTED_LLM_ENABLED=true`.
- `scripts/train_classifier.py` refuses to train until every content type has 30 verified labels and `unknown` has 20. Install `scikit-learn` and `joblib` only when the gate is met.
- Labelled samples must be synthetic or anonymized. `labels/README.md` documents the format, privacy rules and the 30/20 verified-sample gate.
