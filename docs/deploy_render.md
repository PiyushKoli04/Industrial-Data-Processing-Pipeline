# Deploy DocuSheet on Render

This project ships a Docker-based Render Blueprint. The image runs the Flask
app with Waitress, includes Tesseract OCR, and stores data in SQLite on the
service's local disk.

## What gets deployed

| File | Purpose |
|---|---|
| `Dockerfile` | Python 3.12 + Tesseract + the app, served by Waitress |
| `serve.py` | Binds `0.0.0.0:$PORT`, recovers interrupted jobs |
| `render.yaml` | Render Blueprint (Docker web service, free plan) |
| `.dockerignore` | Keeps `.env`, `data/`, fixtures and tests out of the image |
| `app.py` | Optional HTTP Basic auth via `SITE_PASSWORD`, `/healthz` |

## 1. Get the code onto GitHub

Render deploys from a Git repository, not from this computer. The project's
remote is:

```
https://github.com/PiyushKoli04/Industrial-Data-Processing-Pipeline
```

Commit the deployment files and push the branch you want to deploy:

```powershell
git add -A
git commit -m "Add Render deployment"
git push origin online-mode
```

If you do not have push access to that repository, fork it on GitHub first and
push to your fork. Render only needs read access to the repo, which its GitHub
app grants when you connect it.

## 2. Create the Blueprint

1. Sign in at <https://dashboard.render.com>.
2. **New +** → **Blueprint**.
3. Connect GitHub and select the repository (your fork if needed).
4. Pick the branch that contains `render.yaml` (`online-mode` here).
5. Render reads the Blueprint and shows one web service named `docusheet`.
6. When prompted for `SITE_PASSWORD`, enter a strong password. This is the
   login password for the website. Username: `docu`.
7. Apply the Blueprint.

The first Docker build downloads OpenCV, PyMuPDF and Tesseract, so it can take
several minutes. Watch the build log in the dashboard.

## 3. Open the site

After the deploy is live, open:

```
https://docusheet-<suffix>.onrender.com
```

Your browser asks for credentials:

- **Username:** `docu`
- **Password:** the `SITE_PASSWORD` you entered

`/healthz` stays public so Render can health-check the service. Everything else
requires the password.

## Data persistence (important)

The free plan has an **ephemeral filesystem**. Uploads, generated page images,
templates, and the SQLite database reset whenever the service redeploys or
restarts. The app still works; it just starts empty again.

For persistent data:

1. Upgrade the service to a paid instance type.
2. Uncomment the `disk` block in `render.yaml` and set `DATA_DIR` to
   `/var/data` (the Blueprint already does this).
3. Redeploy.

The SQLite database then lives at `/var/data/app.db`.

## Free-plan limits

- **512 MB RAM / 0.1 CPU.** The Blueprint limits uploads to 25 MB, pages to 25,
  and OCR to 200 DPI so a single document fits. Raise these only on a larger
  plan.
- **Sleep after 15 minutes idle.** The first request afterwards takes roughly
  30–60 seconds to wake the service.
- **OCRia-nano model is not bundled.** Tesseract is installed in the image and
  is used for scanned documents. Digital PDFs use their embedded text layer and
  need no OCR. To use OCRia-nano instead, pull the model during the Docker build
  and remove `OCR_BACKEND=tesseract`, but note the extra image size and licence.

## Optional: Phase 5 remote processing

The website above processes documents on Render itself (`APP_MODE=offline`), so
you do not need a second service. If you specifically want the Phase 5 online
mode, deploy the same image a second time as a private or web service with the
start command:

```
python -m remote_service
```

Set on that service:

- `REMOTE_SERVICE_TOKEN` — a long random value
- `REMOTE_RETENTION_HOURS=0`

Then on the main website service:

- `APP_MODE=online`
- `REMOTE_SERVICE_URL=https://<remote-service-host>`
- `REMOTE_SERVICE_TOKEN` — the same value

The remote service is public but rejects every request without the bearer
token, and it deletes uploads immediately after processing. Two free web
services share the 750 free instance hours per month, so this can exhaust the
free allowance; use one service unless you need the split architecture.

## Troubleshooting

| Symptom | Check |
|---|---|
| Build fails on `liteparse` | Render builds on Linux; PyPI must serve the `manylinux` wheel. Check the build log for the Python version. |
| Deploy is live but the page 502s | Service logs; ensure the process binds `$PORT` (it does via `serve.py`). |
| Health check fails | Open `/healthz`; it must return `{"status":"ok"}` without auth. |
| OCR job fails | The image includes Tesseract; digital PDFs should still work. Check the job error on the job page. |
| Data vanished after redeploy | Expected on the free plan. Add a persistent disk as above. |

## Security notes

- Always deploy over HTTPS (Render provides it) and keep `SITE_PASSWORD` set.
- Set `SECRET_KEY` via Render's generated value; do not reuse the example value.
- Uploaded documents stay in your Render service's disk and are never sent
  anywhere unless you deliberately configure Phase 5 online mode.
