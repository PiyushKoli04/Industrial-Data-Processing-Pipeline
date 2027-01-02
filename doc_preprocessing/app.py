"""
app.py - Local web UI for testing the preprocessing pipeline.

Run:   pip install flask opencv-python numpy
       python app.py
Open:  http://127.0.0.1:5000

Everything runs locally; no external services or network calls are used.
Uploaded originals are saved untouched in web_data/uploads, and results go to
web_data/output.
"""

import io
import re
import uuid
import zipfile
from pathlib import Path

from flask import Flask, jsonify, render_template, request, send_file, send_from_directory
from werkzeug.utils import secure_filename

from config import SUPPORTED_DOCUMENT_EXTENSIONS, PreprocessingConfig
from preprocessing import DocumentPreprocessor

BASE = Path(__file__).parent / "web_data"
UPLOAD_DIR, OUTPUT_DIR, PREVIEW_DIR = BASE / "uploads", BASE / "output", BASE / "previews"
for d in (UPLOAD_DIR, OUTPUT_DIR, PREVIEW_DIR):
    d.mkdir(parents=True, exist_ok=True)

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = 100 * 1024 * 1024  # matches the loader's size limit


# ----------------------------------------------------------------------
# Form -> config helpers
# ----------------------------------------------------------------------
def _flag(name: str) -> bool:
    """Checkboxes arrive as 'true'/'false' strings from the page."""
    return request.form.get(name, "false").lower() == "true"


def build_config() -> PreprocessingConfig:
    """Translate submitted form fields into a validated PreprocessingConfig."""
    f = request.form
    binarize_on = _flag("enable_binarization")
    # Blank manual-angle box => automatic detection.
    manual_raw = f.get("deskew_manual_angle", "").strip()
    manual_angle = float(manual_raw) if manual_raw else None
    cfg = PreprocessingConfig(
        enable_grayscale=_flag("enable_grayscale"),
        enable_rotation=True,
        manual_rotation=int(f.get("manual_rotation", 0)),
        enable_resize=_flag("enable_resize"),
        enable_denoise=_flag("enable_denoise"),
        enable_sharpen=_flag("enable_sharpen"),
        enable_deskew=_flag("enable_deskew"),
        enable_contrast=_flag("enable_contrast"),
        enable_binarization=binarize_on,
        enable_speckle_removal=binarize_on and _flag("enable_speckle_removal"),
        denoise_method=f.get("denoise_method", "median"),
        denoise_kernel_size=int(f.get("denoise_kernel_size", 3)),
        threshold_method=f.get("threshold_method", "adaptive"),
        adaptive_block_size=int(f.get("adaptive_block_size", 41)),
        adaptive_c=int(f.get("adaptive_c", 15)),
        clahe_clip_limit=float(f.get("clahe_clip_limit", 2.0)),
        target_long_side=int(f.get("target_long_side", 3000)),
        sharpen_amount=float(f.get("sharpen_amount", 1.0)),
        deskew_method=f.get("deskew_method", "auto"),
        deskew_max_angle=float(f.get("deskew_max_angle", 45)),
        deskew_manual_angle=manual_angle,
        pdf_dpi=int(f.get("pdf_dpi", 300)),
        pdf_max_pages=int(f.get("pdf_max_pages", 50)),
        output_dir=OUTPUT_DIR,
    )
    cfg.validate()  # raises ValueError with a readable message
    return cfg


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------
@app.route("/")
def index():
    return render_template("index.html", extensions=", ".join(SUPPORTED_DOCUMENT_EXTENSIONS))


@app.route("/process", methods=["POST"])
def process():
    file = request.files.get("image")
    if file is None or not file.filename:
        return jsonify(success=False, error="No file uploaded."), 400

    try:
        cfg = build_config()
    except (ValueError, TypeError) as exc:
        return jsonify(success=False, error=f"Invalid settings: {exc}"), 400

    # Store the upload under a unique name, keeping the original extension so
    # the loader's format validation still applies (e.g. a .txt is rejected).
    ext = Path(file.filename).suffix.lower()
    safe_stem = secure_filename(Path(file.filename).stem)[:40] or "upload"
    token = uuid.uuid4().hex[:10]
    upload_path = UPLOAD_DIR / f"{safe_stem}_{token}{ext}"
    file.save(upload_path)

    # process_file handles images and PDFs (every page) and never raises.
    doc = DocumentPreprocessor(cfg).process_file(upload_path, preview_dir=PREVIEW_DIR)
    payload = doc.to_dict()

    def clean(text):
        """Show the user's own filename instead of internal server paths."""
        if not text:
            return text
        return text.replace(str(upload_path), file.filename).replace(upload_path.name, file.filename)

    payload["input_path"] = file.filename
    payload["error"] = clean(payload["error"])
    for pg in payload["pages"]:
        pg["error"] = clean(pg["error"])
        pg["input_path"] = file.filename
        out, prev = pg.pop("output_path"), pg.pop("preview_path")
        pg["output_name"] = Path(out).name if out else None
        pg["processed_url"] = f"/files/output/{Path(out).name}" if out else None
        pg["original_url"] = f"/files/previews/{Path(prev).name}" if prev else None

    if sum(1 for pg in payload["pages"] if pg["processed_url"]) > 1:
        payload["zip_url"] = f"/download/{safe_stem}_{token}.zip"

    if doc.status == "failed":
        upload_path.unlink(missing_ok=True)  # discard rejected uploads
        return jsonify(payload), 422
    return jsonify(payload), 200


@app.route("/download/<name>.zip")
def download_zip(name):
    """All processed pages of one upload as a single ZIP (used for multi-page PDFs)."""
    if not re.fullmatch(r"[A-Za-z0-9_\-]+", name):
        return "Not found", 404
    pages = sorted(OUTPUT_DIR.glob(f"{name}_page*_processed*.png"))
    if not pages:
        return "Not found", 404
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for pth in pages:
            zf.write(pth, pth.name)
    buf.seek(0)
    return send_file(buf, mimetype="application/zip", as_attachment=True,
                     download_name=f"{name}_processed.zip")


@app.route("/files/<kind>/<path:name>")
def files(kind, name):
    folders = {"output": OUTPUT_DIR, "previews": PREVIEW_DIR}
    if kind not in folders:
        return "Not found", 404
    # send_from_directory blocks path traversal (../) automatically.
    return send_from_directory(folders[kind], name)


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=5000, debug=False)
