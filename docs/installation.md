# Installation

DocuSheet runs locally. Documents stay on the machine unless you deliberately
switch to Connected mode and tick the per-upload consent box.

## Requirements

| Item | Requirement |
|---|---|
| Operating system | Windows 10/11, macOS or Linux. The one-click script is for Windows. |
| Python | 3.10 or newer (3.12 is used by the Docker image). |
| Tesseract | Tesseract 5 with `eng.traineddata`. Required for scanned pages. |
| Handwriting model | Optional. OCRia-nano is used only when installed. |
| Disk | About 1 GB for the environment, plus space for `data/`. |
| Network | Not needed for Standard mode after dependencies are installed. |

Digital PDFs with an embedded text layer work without Tesseract or OCRia.

## Windows: one-click start

1. Install Python 3.10+ from <https://www.python.org/downloads/windows/> and tick
   **Add python.exe to PATH**.
2. Install Tesseract using the UB Mannheim Windows build:
   <https://github.com/UB-Mannheim/tesseract/wiki>. Keep the English language
   data selected.
3. Double-click `start.bat` in the project folder.

`start.bat` creates `.venv`, installs `requirements-dev.txt`, runs
`scripts/check_setup.py`, starts the app and opens
<http://127.0.0.1:5000>. The first run is slow because OpenCV, PyMuPDF and the
other dependencies are downloaded.

If Tesseract is not on `PATH`, create `.env` from `.env.example` and set:

```dotenv
TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
```

## Manual setup

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements-dev.txt
copy .env.example .env
python scripts\check_setup.py
python app.py
```

On macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
python scripts/check_setup.py
python app.py
```

Open <http://127.0.0.1:5000>.

## Optional handwriting model

The default `OCR_BACKEND=auto` uses Tesseract first and only invokes OCRia-nano
for handwriting or low-confidence pages. Install the model once:

```powershell
lit models pull ocria-nano
```

The download is about 78 MB. Set `OCR_BACKEND=ocria-nano` to require it for every
page, or `OCR_BACKEND=tesseract` to avoid it entirely. The model weights are not
distributed with this repository and remain under the model's own licence.

## Configuration

Copy `.env.example` to `.env` and edit only what you need.

| Setting | Default | Purpose |
|---|---|---|
| `SECRET_KEY` | local development value | Flask session signing. Change it for any shared deployment. |
| `SITE_PASSWORD` | empty | HTTP Basic auth password (username `docu`). Required on Render. |
| `DATA_DIR` | `./data` | Uploads, pages, results, exports and the SQLite database. |
| `MAX_UPLOAD_MB` | `50` | Per-file and per-request upload limit. |
| `RETENTION_HOURS` | `24` | Age at which local job files are removed. `0` disables cleanup. |
| `CLEANUP_INTERVAL_MINUTES` | `60` | Background cleanup frequency. `0` disables the periodic sweep. |
| `OCR_BACKEND` | `auto` | `auto`, `ocria-nano` or `tesseract`. |
| `OCR_DPI` | `300` | PDF render resolution. Lower it on slow machines. |
| `MAX_PAGES` | `100` | Page limit per document. |
| `LOW_CONFIDENCE_THRESHOLD` | `0.75` | Values below this are flagged for review. |
| `CLASSIFIER_MODEL_PATH` | empty | Optional trained classifier bundle. |
| `SCHEMA_SUGGESTER` | `rules` | `rules`, `local` or `hosted`. |
| `APP_MODE` | `offline` | Initial mode; the saved Settings choice wins after the first switch. |

## Data folder

```text
data/
├── app.db
├── uploads/<job_id>/source.<ext>
├── pages/<job_id>/page-001.png
├── results/<job_id>.json
├── results/<job_id>.meta.json
├── results/<job_id>.suggestion.json
└── exports/<job_id>.xlsx
```

The original file name is stored only in the `jobs.file_name` column. The file
on disk always uses a generated `source.<ext>` name. Nothing under `data/` is
served directly; downloads go through authorized Flask routes.

## Verify the installation

```powershell
.venv\Scripts\python.exe scripts\check_setup.py
.venv\Scripts\python.exe -m pytest
.venv\Scripts\python.exe scripts\benchmark_fixtures.py
```

`check_setup.py` reports Python, packages, Tesseract, English language data,
OCRia availability, storage and the bundled font. The benchmark writes
`data/reports/phase2-benchmark.json`.

## Reset local data

Stop the app, then delete `data/`. The next start recreates the database and
folders. Deleting `data/` removes all jobs, templates and exports.

## Public hosting

Render deployment is documented in [deploy_render.md](deploy_render.md). The app
refuses to start on Render when `SITE_PASSWORD` is empty. Other public hosts must
provide their own authentication, HTTPS and access control.
