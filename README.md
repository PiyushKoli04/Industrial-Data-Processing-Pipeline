# DocuSheet — Document to Excel

Offline-first document processing app. This repository currently contains **Phase 1** of the implementation plan: Flask skeleton, versioned contracts, SQLite jobs, the design system, and a working local ingestion → preprocessing → OCR pipeline with a live job workspace.

## Phase 1 status

**Working**

- Upload via drag-and-drop or file picker, up to 10 files per request and 50 MB per request by default
- File validation: extension, MIME sniffing, empty/oversized files, PDF integrity, encrypted PDFs, page-count limits
- PDF text-layer detection with embedded-text extraction (no OCR needed for digital PDFs)
- 300 DPI PDF page rendering, EXIF orientation normalization and image mode handling
- OpenCV deskew (Hough lines), median denoise and adaptive thresholding
- Tesseract OCR with PSM 3 and PSM 6 fallback, word boxes and confidence
- Single background worker with SQLite progress/error capture and restart recovery
- Live processing page that polls progress and reloads into the review workspace
- Page previews, thumbnail strip, per-page text tabs, word counts and confidence summaries
- `GET /api/jobs` with date filter and search; Stats counts from the jobs table
- CSRF protection on mutating requests, path traversal checks, private file serving
- Self-hosted Outfit variable font and inline SVG icon sprite — no CDN calls
- Responsive design: floating bottom nav under 1024px, left rail at 1024px and up

**Not implemented yet (by phase)**

- Field/table extraction, review grid, schema editor, XLSX export, templates CRUD (Phase 2)
- Classifier, AI suggestions, online mode (Phase 3+)

The job workspace stops at extraction. `review_required` is `true` and no spreadsheet is exported yet.

## Run

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
python app.py
```

Open <http://127.0.0.1:5000>.

Tesseract must be installed for scanned images and scanned PDFs. If `tesseract` is not on `PATH`, set `TESSERACT_CMD` in `.env`, for example:

```dotenv
TESSERACT_CMD=C:\Users\User\AppData\Local\Programs\Tesseract-OCR\tesseract.exe
```

`python scripts/check_setup.py` reports the detected Tesseract version, executable path and English language data. Digital PDFs with an embedded text layer work without Tesseract.

The Phase 0 demo rows have been removed. The workspace starts empty; every item in the list is now produced by the real pipeline.

## UI preview

| Home desktop | Home mobile |
|---|---|
| ![Home desktop](docs/screenshots/home-desktop.png) | ![Home mobile](docs/screenshots/home-mobile.png) |

Additional screens: [Job workspace desktop](docs/screenshots/job-desktop.png), [Job workspace mobile](docs/screenshots/job-mobile.png), [Stats](docs/screenshots/stats-desktop.png), [Templates](docs/screenshots/templates-desktop.png), [Settings](docs/screenshots/settings-desktop.png), [Health check](docs/screenshots/health-mobile.png).

The screenshots were captured with two synthetic fixtures uploaded through the real pipeline; the checked-in database starts empty. UI checks ran headlessly at 1440px and 390px: two-file upload, live processing, embedded-text and OCR result pages, page thumbnails, a rejected damaged PDF, no console errors and no horizontal page overflow at 390px.

## Test

```bash
python -m pytest
python scripts/check_setup.py
```

- `python scripts/make_fixtures.py` writes the 10 synthetic benchmark files to `fixtures/`.
- `python scripts/benchmark_fixtures.py` runs all 10 through ingestion and validates each result against `DocumentResult` v1.
- `python scripts/ui_check_phase1.py` drives Chrome headlessly through upload, processing, review, OCR text, page images and a rejected corrupt PDF at 1440px and 390px. The app must be running on port 5000.

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/api/documents` | Upload one or more files and queue jobs |
| `GET` | `/api/jobs` | List jobs; `date=YYYY-MM-DD` and `q=` filters |
| `GET` | `/api/jobs/<id>` | Status, progress, stage and result availability |
| `GET` | `/api/jobs/<id>/result` | Versioned `DocumentResult` JSON |
| `GET` | `/api/jobs/<id>/pages/<n>` | Rendered page PNG (`?thumb=1` for thumbnail) |
| `GET` | `/api/health` | Database, storage, font and Tesseract checks |

Uploaded source files live under `data/uploads/<job_id>/`, page images under `data/pages/<job_id>/`, and results under `data/results/`. They are served only through the authorized job routes.

## Project notes

- `ui-reference.jpg` was referenced in the build prompt but was not present in the project folder. The UI follows the supplied colour tokens, spacing, radius, typography, bento layout and navigation rules.
- The environment has Python 3.10.11; the implementation plan suggested 3.11+. The code is compatible with 3.10.
- All generated fonts, icons, CSS and JavaScript are bundled locally. No runtime network requests are made.
- `DocumentResult` contract v1 is unchanged. Page-level OCR metadata (engine, PSM, skew angle, preprocessing steps) is stored in a sidecar `*.meta.json` so the versioned contract stays strict.
