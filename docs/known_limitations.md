# Known limitations

These are current, deliberate limits. Do not present any of them as solved
without new evidence.

## Accuracy and evaluation

- **No verified accuracy result exists yet.** The 20 documents produced by
  `scripts/make_fixtures.py` are synthetic smoke-test fixtures. Only 10 have
  labels in `labels/documents.jsonl`, and those labels are provisional
  (`"verified": false`). None of the fixtures are verified ground truth.
- **The statistical classifier is not trained.** Training requires 30 verified
  samples per content type plus 20 verified `unknown` samples. The dataset does
  not meet that gate, so `scripts/train_classifier.py` exits with code 2 and no
  model is written. The deterministic rules baseline is the only active
  classifier.
- **No F1, accuracy or field exact-match target is claimed as met.** Those
  metrics require human-verified labels.
- **The under-10-seconds-per-page target is not asserted.** Timings depend on
  the machine, OCR engine and document. `scripts/benchmark_fixtures.py` records
  observed timings in `data/reports/phase2-benchmark.json` but does not treat
  them as a pass/fail target.
- **The expected schemas used for suggestion acceptance are provisional.** The
  Phase 4 acceptance target stays pending until those labels are verified.

## Document understanding

- Handwriting support depends on OCRia-nano and is best-effort. Cursive,
  overlapping and very low-resolution handwriting will be flagged for review or
  fail; it is not guaranteed.
- Complex tables (merged cells, nested headers, multi-line cells, tables that
  span pages) are only partially reconstructed. Always check the table sheet.
- Checkboxes, signatures, stamps, diagrams and photographs are not interpreted.
- Rotated and skewed pages are deskewed, but severe perspective distortion is
  not corrected.
- OCR is English-only unless additional Tesseract language data is installed;
  the app does not expose a language picker.
- Password-protected PDFs are rejected; the user must remove the password first.
- Scanned documents with faint, noisy or low-contrast text may produce empty or
  low-confidence fields. Missing data is flagged, never guessed.

## Classification

- The rules baseline recognizes `receipt`, `invoice`, `evaluation_sheet`,
  `prescription`, `form` and `unknown`. Conflicting or weak signals route to
  `unknown`, which keeps every field for manual mapping.
- A trained model is used only when `CLASSIFIER_MODEL_PATH` points to a bundle
  that passes the gate. Loading failures silently fall back to rules.
- Per-type profiles were tuned on synthetic documents, not on a verified
  real-world corpus.

## Processing and scale

- One background worker per process. Jobs run sequentially; there is no
  multi-worker queue, priority or distributed execution.
- SQLite is the queue and system of record. Only one app process may use a
  `DATA_DIR`; multiple processes will contend for the database and the worker.
- Very large jobs are bounded by `MAX_UPLOAD_MB`, `MAX_PAGES` and available
  memory. A 100-page scan can take many minutes on a small instance.
- The online mode does not show page previews because the shared contract has
  no image field. Only text, words, fields, tables and metadata cross the
  network.
- The remote service does not queue or persist results; the local app remains
  the system of record. TLS and certificates are the operator's responsibility.

## Retention and data

- Cleanup deletes uploads, page images, results and exports after
  `RETENTION_HOURS`. Templates and the SQLite rows are kept, but an expired job
  cannot be retried or exported. `RETENTION_HOURS=0` disables cleanup.
- Render's free plan has an ephemeral filesystem. Without a persistent disk,
  every redeploy or restart starts empty.
- There is no backup, restore, audit trail or per-user data separation. HTTP
  Basic auth is a single shared login, not multi-user accounts.
- Local use has no authentication unless `SITE_PASSWORD` is set. Do not expose a
  local instance to an untrusted network.

## Interface and platform

- The one-click `start.bat` is Windows-only. macOS and Linux use the manual
  commands in [installation.md](installation.md).
- The interface is English-only.
- UI checks require Playwright and Google Chrome; they are not part of the
  default pytest run.
- No email, webhook or notification integration exists; job status is visible
  only in the app.

## Packaging

- OCRia-nano weights are not distributed with this repository and remain under
  their own licence.
- The Docker image is built for Render. Other hosts can run the same image, but
  their storage, TLS and authentication setup is the operator's job.
- There is no signed installer or auto-updater.
