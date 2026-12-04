# DocuSheet — Document to Excel

Offline-first document processing app. This repository currently contains **Phase 0** of the implementation plan: Flask skeleton, versioned contracts, SQLite jobs, the complete design system, the Home screen, Templates, Stats, Settings, and Health check.

## Phase 0 status

**Working**

- Flask app factory with page and API blueprints
- SQLite `jobs` and `templates` tables
- Pydantic v2 contracts for `DocumentResult` and `OutputSchema`
- CSRF protection for mutating requests, path traversal checks, safe upload validation
- Home screen with sample job data, search, day filtering via `GET /api/jobs`
- Stats counts from the jobs table
- Health check for database, storage, bundled font and Tesseract
- Self-hosted Outfit variable font and inline SVG icon sprite — no CDN calls
- Responsive design: floating bottom nav under 1024px, left rail at 1024px and up
- Tests for contracts, storage, database filters, APIs, CSRF, and pages

**Not connected yet (by phase)**

- Upload processing, PDF rendering, OCR, job runner (Phase 1)
- Field/table extraction, review grid, schema editor, XLSX export, templates CRUD (Phase 2)

The upload card is an interactive preview. It lists selected files locally and does not send them anywhere.

## Run

```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
python scripts/seed_samples.py
python app.py
```

Open <http://127.0.0.1:5000>.

Sample jobs are marked `is_sample = 1` and can be replaced or removed later:

```bash
python scripts/seed_samples.py --reset   # replace samples
python scripts/seed_samples.py --clear   # remove samples
```

## UI preview

| Desktop | Mobile |
|---|---|
| ![Home desktop](docs/screenshots/home-desktop.png) | ![Home mobile](docs/screenshots/home-mobile.png) |

Additional screens: [Stats](docs/screenshots/stats-desktop.png), [Templates](docs/screenshots/templates-desktop.png), [Settings](docs/screenshots/settings-desktop.png), [Job workspace](docs/screenshots/job-desktop.png), [Health check](docs/screenshots/health-mobile.png).

UI checks were run headlessly at 1440px and 390px. Search, day filtering, the mobile nav, and the health dialog were exercised; there were no console errors and no horizontal page overflow at 390px.

## Test

```bash
python -m pytest
python scripts/check_setup.py
```

## Install Tesseract (needed for Phase 1)

Install the UB Mannheim Windows build with English language data, then set `TESSERACT_CMD` in `.env` if it is not on `PATH`. The Health check will report the detected version.

## Project notes

- `ui-reference.jpg` was referenced in the build prompt but was not present in the project folder. The UI follows the supplied colour tokens, spacing, radius, typography, bento layout and navigation rules.
- The environment has Python 3.10.11; the implementation plan suggested 3.11+. The code is compatible with 3.10.
- All generated fonts, icons, CSS and JavaScript are bundled locally. No runtime network requests are made.
