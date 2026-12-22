# Offline Windows installer

This repository can produce a single **`DocuSheet-Setup-<version>.exe`** for
Windows 10/11 x64. The installer bundles everything the app needs:

- embeddable Python 3.10 runtime and all Python dependencies
- the Flask app, templates, static assets and bundled fonts
- Tesseract OCR, its DLLs and `tessdata/eng.traineddata`
- the OCRia-nano handwriting model (unless built with `--without-ocr`)

The installed app runs entirely on `127.0.0.1`. It needs **no internet, no LAN,
no Docker, no Python installation, and no administrator rights** (default
per-user install).

## User experience

1. Copy `DocuSheet-Setup-<version>.exe` to the PC.
2. Double-click it, then **Next → Install**.
3. A **DocuSheet** icon appears in the Start Menu and on the Desktop (the
   desktop icon can be unticked on the Additional Tasks page).
4. Click the icon: the local server starts and the browser opens automatically.
5. A **Stop DocuSheet** shortcut shuts the background server down.
6. Uninstall through **Settings → Apps → DocuSheet**.

Data is stored per Windows user in:

```text
%LOCALAPPDATA%\DocuSheet\data
%LOCALAPPDATA%\DocuSheet\logs\launcher.log
%LOCALAPPDATA%\DocuSheet\config.env        (optional advanced settings)
```

Uninstalling removes the application but leaves the data folder in place.

## Build requirements

On the build machine only:

- Windows 10/11 x64
- Python 3.10 x64 with `pip` and internet access
- [Inno Setup 6](https://jrsoftware.org/isinfo.php)
- Tesseract installed, or pass `--tesseract-dir`

The target PCs need none of these.

## Build

From the repository root:

```powershell
python scripts/build_installer.py
```

This downloads the embeddable Python runtime and dependencies, installs the
OCRia-nano model, copies Tesseract, and compiles the installer. The first build
can take several minutes and produces a payload of roughly 515 MB and an
installer of roughly 200 MB.

Output:

```text
dist\DocuSheet-Setup-<version>.exe
```

Useful options:

```powershell
# Tesseract only, smaller build, no handwriting model
python scripts/build_installer.py --without-ocr

# Explicit Tesseract location
python scripts/build_installer.py --tesseract-dir "C:\Program Files\Tesseract-OCR"

# Build the payload only, without compiling the installer
python scripts/build_installer.py --skip-inno

# Reuse an existing payload and only recompile
python scripts/build_installer.py --skip-deps

# Also produce a portable ZIP of the payload (~220 MB)
python scripts/build_installer.py --portable

# Refresh the payload and portable ZIP without recompiling the installer
python scripts/build_installer.py --skip-deps --skip-inno --portable
```

If Inno Setup is installed in a non-standard location, pass
`--iscc "C:\path\to\ISCC.exe"`.

## Silent install (IT deployment)

```powershell
DocuSheet-Setup-0.6.0.exe /VERYSILENT /NORESTART /SUPPRESSMSGBOXES
```

The installer is per-user by default and never needs administrator rights. IT
can override this from the command line with `/CURRENTUSER` or `/ALLUSERS`.

Per-user install location:

```text
%LOCALAPPDATA%\Programs\DocuSheet
```

Shortcuts are created under the current user's Start Menu folder and Desktop.

## Verify the offline build

1. Disconnect the target PC from the internet and LAN.
2. Install and launch DocuSheet.
3. Upload a PDF or image, review it, and export an XLSX.
4. Open `http://127.0.0.1:8765/api/health` (or the port in
   `%LOCALAPPDATA%\DocuSheet\run\server.json`) to check OCR diagnostics.

The launcher sets `APP_MODE=offline`, disables hosted LLM use, and defaults schema
suggestions to the rules engine. It also sets `HF_HUB_OFFLINE=1` so the bundled
model is never fetched from the network.

## Code signing and SmartScreen

Unsigned installers trigger Windows SmartScreen warnings. For industry
deployment, sign the installer and optionally the bundled executables:

```powershell
signtool sign /fd SHA256 /tr http://timestamp.digicert.com /td SHA256 ^
  /f certificate.pfx /p <password> dist\DocuSheet-Setup-0.6.0.exe
```

Keep the signing certificate private and use a timestamp authority.

## Licensing notes

- Tesseract is distributed under the Apache License 2.0. Its licence is bundled
  at `tesseract\LICENSE.txt` in the installed app.
- OCRia-nano weights are downloaded from Hugging Face through LiteParse and are
  covered by their own model licence, not LiteParse's open-source licence.
  Confirm redistribution rights before shipping the installer outside your
  organisation. The model's `LICENSE` file is included in `models\ocria-nano`.
- Python and the Python packages keep their respective licences in
  `runtime\Lib\site-packages`.

## Troubleshooting

| Symptom | Check |
|---|---|
| Installer will not start | Windows 10/11 x64 required; unsigned builds may show SmartScreen |
| App does not open | `%LOCALAPPDATA%\DocuSheet\logs\launcher.log` |
| Port already in use | The launcher automatically picks a free loopback port |
| OCR fails | Open `http://127.0.0.1:<port>/api/health`; confirm Tesseract/OCRia status |
| Handwriting not recognised | Build without `--without-ocr`; check the model folder exists in the install directory |
| Browser does not open | Open the URL written to `%LOCALAPPDATA%\DocuSheet\run\server.json` manually |
| Stop shortcut does nothing | The server may already be stopped; launch DocuSheet again |
