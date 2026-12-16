# User guide

## Upload

1. Open <http://127.0.0.1:5000>.
2. Drag files onto the upload area or use the file picker.
3. Up to 10 files can be queued at once. Each file becomes its own job.
4. Supported formats: PDF, JPG, JPEG, PNG, TIF and TIFF.

Standard mode processes everything on this computer. Connected mode sends the
file to the configured service only after you tick the consent box for that
upload.

## Processing

The job page polls progress automatically. Digital PDFs use their embedded text
layer. Scanned pages are straightened, cleaned and read by OCR. When the job
finishes it moves to **Needs review**.

If a job fails, the page explains why and offers **Retry processing**. Retry
runs the same stored upload again in the same mode. If a Connected-mode job also
offers **Process here instead**, that is a separate choice: it switches that one
job to the built-in reader. Nothing is sent anywhere unless you choose it.

## Review and correct

The review workspace shows the extracted fields and tables with confidence
highlighting. Low-confidence values are marked. Edit a value and save; the
change is written back to the result JSON and marked `manually_edited`.

## Define the Excel structure

- Add, rename, reorder or delete columns.
- Choose a type: text, integer, decimal, date or boolean.
- Map a column to a field, a table column, a constant or a blank.
- Add multiple sheets and choose document or page record mode.
- Mark columns as required.
- Preview the generated rows before exporting.

A schema suggestion may pre-fill the editor. It is **not approved** until you
click **Save & approve schema**. Export stays locked until then.

## Export

Click **Export XLSX** after approving a schema. The workbook contains typed
cells, frozen headers, autofilters, source columns and a `Review Required` sheet
when there are warnings. IDs stay text, so leading zeros survive.

If export returns an error, check that a schema is approved and that the result
file still exists.

## Templates

Save an approved schema as a named template. Templates are listed on the
Templates page and ranked against the current document's fields and table
headers in the review workspace. A match is a suggestion; you still choose it
and approve the schema.

## Stats, settings and health

- **Stats** shows job counts, pages, average confidence and template counts.
- **Settings** switches Standard/Connected mode and shows classifier status.
- **Health** checks the database, storage, bundled font, Tesseract, handwriting
  OCR and the schema suggester.

## Retention

`RETENTION_HOURS` controls how long local job files are kept. At startup and
every `CLEANUP_INTERVAL_MINUTES`, old jobs are marked **Expired** and their
uploads, pages, results and exports are removed. Templates and the database are
not removed. Set `RETENTION_HOURS=0` to disable cleanup.

Expired jobs cannot be retried or exported. Upload the document again if you
still need it.

## Connected mode

Connected mode requires a configured remote URL and token. Every upload asks
for consent. If the service fails, the job is marked failed and the stored
upload remains available for retry or the explicit offline fallback.

See [online_mode.md](online_mode.md) for the remote service and consent details.

## Where files live

Uploads, page images, results and exports are under `data/`. They are not served
directly; downloads pass through authorized routes. Deleting `data/` resets the
application.

## Known limitations

See [known_limitations.md](known_limitations.md) before promising accuracy for
handwriting, complex tables or classification.
