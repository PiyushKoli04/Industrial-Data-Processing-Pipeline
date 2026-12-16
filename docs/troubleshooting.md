# Troubleshooting

Start with `python scripts/check_setup.py` and `GET /api/health`. They report the
Python version, installed packages, Tesseract, English language data,
OCRia-nano, storage, the bundled font and the active schema suggester.

## The app does not start

| Message | Cause | Fix |
|---|---|---|
| `SITE_PASSWORD must be set before deploying on Render` | `RENDER` is set and `SITE_PASSWORD` is empty. This is intentional: public deployments must fail closed. | Add `SITE_PASSWORD` in the Render dashboard, then redeploy. |
| `Address already in use` / `OSError: [WinError 10048]` | Port 5000 is taken. | Stop the other process, or set `PORT` (Render) / run behind a different port for local use. |
| `ModuleNotFoundError` | Dependencies are missing or the wrong interpreter is active. | Run `pip install -r requirements-dev.txt` inside `.venv`. |
| `sqlite3.OperationalError: unable to open database file` | `DATA_DIR` does not exist or is not writable by the process. | Create the directory, fix permissions, or point `DATA_DIR` at a writable location. |

## Tesseract is missing or fails

Symptoms: scanned jobs fail with an OCR error; `/api/health` shows
`tesseract` as missing; `check_setup.py` warns about the binary or
`eng.traineddata`.

1. Install Tesseract 5 with English language data.
2. If it is not on `PATH`, set the executable explicitly:

   ```dotenv
   TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
   ```

3. Restart the app and rerun `python scripts/check_setup.py`.

Digital PDFs with a text layer do not need Tesseract. Set
`OCR_BACKEND=tesseract` to avoid OCRia-nano entirely.

## Handwriting OCR is unavailable

`lit models pull ocria-nano` downloads the optional model (about 78 MB). Without
it, `OCR_BACKEND=auto` still reads printed pages with Tesseract. If a page needs
handwriting OCR and the model is missing, the page fails rather than returning
guessed text.

Check `python -c "from liteparse import models; print(models.status('ocria-nano'))"`
and `/api/health`.

## A job failed

The job page shows the error. Use **Retry processing** to run the same stored
upload again in the same mode. Retry requires the upload file to still exist; if
it was removed by retention cleanup, the API returns `409` and you must upload
the document again.

For a Connected-mode job that failed remotely, **Process here instead** switches
that one job to the local pipeline. It is a separate, explicit choice.

## Upload rejected

| Reason | Fix |
|---|---|
| Unsupported extension | Use PDF, JPG, JPEG, PNG, TIF or TIFF. |
| File is too large | Raise `MAX_UPLOAD_MB` or split the document. |
| MIME type does not match the extension | Re-export the file; renamed executables and disguised files are rejected. |
| Encrypted or damaged PDF | Remove the PDF password and repair the file before uploading. |
| Too many pages | Raise `MAX_PAGES` or split the document. |

## Export returns 409

The schema has not been approved, the result file is missing, or the job is not
in `review`/`exported` state. Open the review page, click **Save & approve
schema**, then export. A suggestion is never approved automatically.

## A job is Expired

`RETENTION_HOURS` has passed and cleanup removed the upload, pages, results and
exports. Expired jobs cannot be retried or exported. Upload the document again,
or raise/disable retention (`RETENTION_HOURS=0`) if you need files kept longer.

## Processing is slow

- Use `OCR_BACKEND=tesseract` for printed text or lower `OCR_DPI` (for example
  `200`).
- Large PDFs are processed page by page on one worker; there is no parallel
  job execution by design.
- On Render's free plan the CPU is shared and heavily throttled. Expect tens of
  seconds per scanned page. A 100-page document can take many minutes.

## The database is locked

Only one app process may use a given `DATA_DIR`. Stop duplicate `python app.py`
or `serve.py` processes, or point each instance at its own `DATA_DIR`.

## Data disappeared

- On Render's free plan the filesystem is ephemeral; a redeploy or restart
  resets uploads, results and the database. Attach a persistent disk for real
  use.
- Locally, check whether retention cleanup expired the job, or whether `data/`
  was deleted.

## Tests fail or skip

`1 skipped` is expected when the OCRia-nano model is not installed; the test
skips instead of downloading it. Tesseract-dependent tests run when the binary
is found. Run the suite with:

```powershell
.venv\Scripts\python.exe -m pytest -q
```

UI checks (`scripts/ui_check_phase*.py`) additionally need Playwright and Google
Chrome, and some start their own temporary server.

## Where the logs are

The app logs to the console. Job errors are stored in the `jobs.error` column
and shown on the job page. Logs deliberately exclude document text, file names
and tokens. On Render, use the service log stream in the dashboard.
