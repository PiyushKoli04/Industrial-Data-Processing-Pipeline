# Architecture

DocuSheet is a local Flask application with a single background worker and a
SQLite job queue. OCR, document understanding and Excel output are separate
stages. Every engine returns the same versioned `DocumentResult` contract.

```text
Browser (Jinja + vanilla JS)
              |
              v
       Flask application
              |
  upload -> job row -> single worker
              |             |
              |             v
              |      OfflineAdapter or RemoteAdapter
              |             |
              |             v
              |      DocumentResult v1 (JSON)
              |             |
              +--> review API / schema editor / validation
                            |
                            v
                    openpyxl workbook
```

## Request flow

1. `POST /api/documents` validates extension, size, MIME sniffing and PDF
   integrity, writes the upload to `data/uploads/<job_id>/source.<ext>`, inserts
   a `queued` row and submits the job to the worker.
2. The worker marks the job `processing`, renders pages at the configured DPI,
   extracts embedded PDF text where possible, preprocesses scanned pages, runs
   OCR, then extracts fields and tables.
3. The result is written to `data/results/<job_id>.json`; OCR metadata and the
   unapproved schema suggestion are written to sidecar files. The job becomes
   `review`.
4. The review workspace edits values through `PUT /api/jobs/<id>/records` and
   approves a schema through `POST /api/jobs/<id>/schema`.
5. `GET /api/jobs/<id>/export.xlsx` validates, maps records and writes the
   workbook to `data/exports/<job_id>.xlsx`. The job becomes `exported`.

Job states: `queued -> processing -> review -> exported`, with `failed` for
errors and `expired` after retention cleanup.

## Modules

| Area | Files |
|---|---|
| App factory, auth, CSRF, security headers | `app.py` |
| Settings | `config.py`, `.env.example` |
| Database, queue and migrations | `db.py` |
| HTTP API | `routes/api.py` |
| Pages | `routes/pages.py` |
| Upload validation and PDF/image ingestion | `services/ingestion.py` |
| Preprocessing | `services/preprocessing.py` |
| OCR engines | `services/ocr.py` |
| Field extraction | `services/fields.py` |
| Table detection | `services/tables.py` |
| Layout helpers | `services/layout.py` |
| Per-type profiles | `services/profiles.py` |
| Rules classification and gated model | `services/classification.py`, `services/classifier.py` |
| Schema suggestions | `services/schema_suggester.py` |
| Mapping, validation and Excel | `services/mapping.py`, `services/validation.py`, `services/excel_generator.py` |
| Templates | `services/templates_store.py`, `services/template_matching.py` |
| Retention cleanup | `services/cleanup.py` |
| Worker | `services/runner.py` |
| Processing adapters | `adapters/` |
| Remote FastAPI service | `remote_service/` |

## Processing adapters

`adapters/base.py` defines the `ProcessingAdapter` protocol and the shared error
hierarchy. `OfflineAdapter` runs the local pipeline. `RemoteAdapter` sends the
same bytes to the FastAPI service and validates the returned contract before the
local app accepts it. Both paths produce the same `DocumentResult`.

A remote failure is never retried automatically. The job is marked `failed` with
`fallback_available=1`. The user can retry the same mode or explicitly choose
the offline fallback from the job page.

## Storage

- `data/uploads/<job_id>/source.<ext>`: the uploaded bytes.
- `data/pages/<job_id>/page-NNN.png`: rendered pages and thumbnails.
- `data/results/<job_id>.json`: the contract result.
- `data/results/<job_id>.meta.json`: OCR engine, PSM, skew and page metadata.
- `data/results/<job_id>.suggestion.json`: unapproved schema suggestion.
- `data/exports/<job_id>.xlsx`: generated workbook.
- `data/app.db`: jobs, templates and persisted settings.

Uploads and exports are outside `static/` and are served only through Flask
routes. On-disk upload names are generated; the original name is metadata only.

## Security

- CSRF token required on every mutating request.
- Session cookie marked `Secure` on Render.
- Security headers: `nosniff`, `DENY`, `no-referrer` and a self-only CSP.
- Path traversal checks on every job and artifact lookup.
- Per-job upload directories.
- HTTP Basic auth when `SITE_PASSWORD` is set.
- Render refuses to start without `SITE_PASSWORD` (fail closed).
- No document text, file names or tokens in application logs.
- Secrets come from environment variables; `.env` is ignored by git.

## Retention cleanup

`services/cleanup.py` enforces `RETENTION_HOURS`. At process startup it marks old
jobs `expired` and removes their upload, page, result, suggestion and export
files. A daemon thread repeats the sweep every `CLEANUP_INTERVAL_MINUTES`.
`RETENTION_HOURS=0` disables cleanup so a missing setting cannot wipe data.

## Classification and suggestions

The rules baseline is always available. A TF-IDF/logistic-regression model is
loaded only when `CLASSIFIER_MODEL_PATH` points at a trained bundle. Training is
gated on verified samples: 30 per content type and 20 `unknown`. The current
dataset is provisional, so the app never claims a trained-model F1 result.

Schema suggestions are generated after extraction. Rules are the default. A
local or hosted model can be enabled explicitly, but a suggestion is never
approved automatically: the user must save it before export.

## Tests

`pytest` covers contracts, ingestion, preprocessing, OCR adapters, extraction,
mapping, validation, Excel formatting, review/schema APIs, templates,
classification, suggestions, adapters, remote service, security, cleanup,
retry, golden workbook output and the synthetic fixture matrix. UI checks in
`scripts/ui_check_phase*.py` require Playwright and Google Chrome.
