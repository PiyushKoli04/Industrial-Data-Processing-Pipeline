# Online mode (Phase 5)

DocuSheet can process documents with a local pipeline or with a remote
FastAPI service. Offline mode is the default. Online mode is a deliberate,
per-upload choice:

1. A remote URL and access token must be configured.
2. An operator switches the persisted processing mode in **Settings**.
3. The user ticks a consent box on the upload screen for each upload.
4. Only then is the document read from local storage and sent to the service.

If the online service fails, the job is marked **failed** and the job page asks
whether to process the stored upload offline. Nothing is retried or sent
anywhere else automatically.

## Architecture

```
Flask app (local)                         FastAPI service (remote host)
──────────────────                        ────────────────────────────
upload ──► consent ──► RemoteAdapter ──► POST /v1/process  (Bearer token)
                       │                 │
                       │                 └─ reuses OfflineAdapter pipeline
                       ▼
                DocumentResult v1  ◄────── JSON response, same contract
```

- `adapters/base.py` defines the formal `ProcessingAdapter` protocol,
  `AdapterHealth` and the error hierarchy.
- `adapters/offline_adapter.py` contains the local ingestion, OCR, extraction,
  classification and profiling pipeline.
- `adapters/remote_adapter.py` is the HTTP client. It validates the returned
  `DocumentResult` before the local app accepts it.
- `remote_service/` exposes the FastAPI service and reuses the same
  `OfflineAdapter`, so both modes share validation and extraction code.
- The versioned `DocumentResult` contract (`contract_version == "1.0"`) is
  identical in both modes. Page images, suggestions and OCR metadata remain
  local sidecars; they are not part of the contract.

## Remote service API

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `GET` | `/health` | none | Liveness only; returns `{"status":"ok"}` |
| `GET` | `/v1/health` | Bearer | Version, contract version, limits and retention |
| `POST` | `/v1/process` | Bearer | Multipart upload (`file`, optional `job_id`); returns `DocumentResult` JSON |

`POST /v1/process` limits:

- extension allow-list: PDF, JPG, JPEG, PNG, TIF, TIFF
- `REMOTE_MAX_UPLOAD_MB` (default 50 MB)
- `REMOTE_MAX_PAGES` (default 100)
- a declared `Content-Length` above the limit plus multipart slack is rejected
  with `413` before the body is read; the body is also read with a hard byte cap
- unsupported extensions return `415`; invalid PDFs or contract problems return
  `422`; an invalid or missing bearer token returns `401`

The service refuses to start when `REMOTE_SERVICE_TOKEN` is empty. Token
comparison uses `secrets.compare_digest`. There is no unauthenticated processing
endpoint and no OpenAPI/docs route is exposed.

## Client error mapping

| Remote result | Adapter error | Job behaviour |
|---|---|---|
| connection failure | `AdapterUnavailableError` | failed, offline fallback offered |
| timeout | `AdapterTimeoutError` | failed, offline fallback offered |
| `401` / `403` | `AdapterAuthError` | failed, offline fallback offered |
| `413` or client-side size limit | `AdapterSizeError` | failed, offline fallback offered |
| `400` / `415` / `422` or contract mismatch | `AdapterValidationError` | failed, fixed input needed |
| `429` | `AdapterRateLimitError` | failed, retry later |
| `5xx` | `AdapterServiceError` | failed, offline fallback offered |

The fallback is never automatic. The failed job stores the original upload
locally (subject to the local retention setting) and exposes
`POST /api/jobs/<id>/fallback`, which requeues the same upload in offline mode
only after an explicit button click and confirmation.

## Consent and privacy

- Online mode renders a consent notice before upload. The checkbox is required;
  the server independently rejects an online upload without `consent=1`.
- The job row records `processing_mode`, `consent_at` and
  `fallback_available`. Consent is per upload, not a global setting.
- The remote service does not log file names, document text, tokens or result
  contents. Request logging is disabled in the provided runner.
- No result JSON is written on the remote host. When
  `REMOTE_RETENTION_HOURS=0` (default), the uploaded source file is deleted in a
  `finally` block immediately after processing. A periodic sweep only matters
  for a positive retention window.
- If `REMOTE_RETENTION_HOURS > 0`, only the uploaded source file is kept for
  that window; results are still not persisted. Choose a value only if your
  policy requires replay or audit of uploads.
- The local app's own `RETENTION_HOURS` (default 24) is separate from the remote
  service retention policy. Local uploads and results remain on this computer.

## TLS and hosting

The service should listen on loopback and sit behind an HTTPS reverse proxy. The
proxy is the only public listener and must terminate TLS with a valid
certificate for the configured hostname. Keep the bearer token out of URLs,
browser storage and logs.

Generic Caddy example (replace the hostname; Caddy obtains a certificate):

```caddyfile
processing.example.com {
    reverse_proxy 127.0.0.1:8000
}
```

Generic nginx example (replace the hostname and certificate paths):

```nginx
server {
    listen 443 ssl;
    server_name processing.example.com;

    ssl_certificate     /etc/ssl/certs/processing.example.com.pem;
    ssl_certificate_key /etc/ssl/private/processing.example.com.key;

    client_max_body_size 51m;

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Set `REMOTE_SERVICE_URL` to the public HTTPS origin, for example
`https://processing.example.com`. During local testing it can point at
`http://127.0.0.1:8000`. Keep `REMOTE_VERIFY_TLS=true`; disable it only for a
throwaway local certificate you control.

These snippets are documentation, not deployment automation. This repository
does not include container, cloud or reverse-proxy deployment files.

## Running locally for tests

Generate a long random token and use the same value in both processes:

```powershell
$env:REMOTE_SERVICE_TOKEN = "replace-with-a-long-random-token"
$env:REMOTE_SERVICE_URL = "http://127.0.0.1:8000"
python -m remote_service
```

In a second terminal, with the same token in `.env` or the environment:

```powershell
python app.py
```

Then open Settings, test the connection, switch to **Online**, upload a file and
tick the consent box. No external host is required. Production hosting is
intentionally left to the operator because TLS, certificate management and
network policy depend on the target environment.

## Verification

```powershell
python -m pytest tests/test_phase5_adapters.py tests/test_phase5_consent_fallback.py tests/test_phase5_remote_service.py tests/test_phase5_integration.py
```

The integration test starts the FastAPI app on loopback, processes the same
fixture with both adapters, validates both against the `DocumentResult` contract
and compares the serialized results. Other tests cover token auth, size/page
limits, consent enforcement, no automatic fallback, exact fallback behaviour,
retention cleanup and error mapping.

## Limitations

- The shared contract has no page-image field. Online jobs therefore show text
  and extracted fields but not source page previews; the UI states this
  explicitly.
- The remote service does not queue or persist jobs. The local app remains the
  system of record for job status and retention.
- The remote service uses its own process configuration. See
  `remote_service/settings.py`; optional tuning keys use the `REMOTE_` prefix
  (for example `REMOTE_OCR_BACKEND`).
