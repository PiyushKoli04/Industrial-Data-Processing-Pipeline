"""
test_pipeline.py - Builds synthetic test documents and runs the pipeline on them.

Cases: clear, blurry, rotated, low-contrast, noisy, plus invalid inputs.
Run:  python test_pipeline.py
"""

import hashlib
import shutil
from pathlib import Path

import cv2
import numpy as np

from config import PreprocessingConfig
from preprocessing import DocumentPreprocessor, estimate_skew_angle

TEST_DIR, OUT_DIR = Path("test_images"), Path("test_output")
rng = np.random.default_rng(42)

LINES = ["INVOICE No. 2024-0183", "Customer: Acme Traders Pvt Ltd", "Item        Qty     Rate    Amount",
         "Steel bolts M8    100    2.50    250.00", "Copper wire 2mm    40   12.00    480.00",
         "Packing charges                  35.00", "Total payable                   765.00"]


def make_clear(w=1700, h=2200) -> np.ndarray:
    """White A4-like page with several text lines."""
    img = np.full((h, w, 3), 255, np.uint8)
    y = 200
    for _ in range(3):                      # repeat to fill a page with lines
        for line in LINES:
            cv2.putText(img, line, (150, y), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (20, 20, 20), 2, cv2.LINE_AA)
            y += 90
        y += 60
    return img


def rotate(img, angle):
    h, w = img.shape[:2]
    m = cv2.getRotationMatrix2D((w / 2, h / 2), angle, 1)
    return cv2.warpAffine(img, m, (w, h), borderValue=(255, 255, 255))


def make_ruled_photo(angle=-18.0):
    """Mimics a phone photo of a ruled notebook: dark surroundings, uneven light, tilted page."""
    page = np.full((2000, 1300, 3), 215, np.uint8)
    for y in range(120, 1950, 48):                       # ruled lines
        cv2.line(page, (0, y), (1300, y), (150, 140, 130), 2)
    cv2.line(page, (140, 0), (140, 2000), (160, 150, 200), 2)   # margin
    for i, line in enumerate(LINES * 2):
        cv2.putText(page, line, (180, 160 + i * 96), cv2.FONT_HERSHEY_SIMPLEX, 1.0, (60, 40, 30), 2, cv2.LINE_AA)
    canvas = np.full((2800, 2200, 3), 35, np.uint8)      # dark background
    canvas[400:2400, 450:1750] = page
    tilted = rotate(canvas, angle)
    shade = np.tile(np.linspace(0.45, 1.0, tilted.shape[1])[None, :, None], (tilted.shape[0], 1, 1))
    return np.clip(tilted * shade, 0, 255).astype(np.uint8)


def make_cases():
    base = make_clear()
    noisy = base.astype(np.int16) + rng.normal(0, 25, base.shape).astype(np.int16)
    sp = rng.random(base.shape[:2])                       # salt & pepper specks
    noisy[sp < 0.01] = 0
    noisy[sp > 0.99] = 255
    low = (base.astype(np.float32) * 0.25 + 150).astype(np.uint8)   # greys 150..175
    return {
        "clear": base,
        "blurry": cv2.GaussianBlur(base, (0, 0), 3.0),
        "rotated": rotate(base, 7.0),                      # true tilt = 7 deg
        "low_contrast": low,
        "noisy": np.clip(noisy, 0, 255).astype(np.uint8),
        "photo_rotated_18": make_ruled_photo(-18.0),       # large tilt, dark background
        "photo_rotated_plus25": make_ruled_photo(25.0),    # opposite direction
    }


def make_pdfs(paths):
    """Build PDF fixtures with reportlab (a test-only dependency)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.utils import ImageReader
    from reportlab.pdfgen import canvas

    pdfs = {}
    # 1) Vector-text PDF, 3 pages (no embedded images)
    p = TEST_DIR / "text_3_pages.pdf"
    c = canvas.Canvas(str(p), pagesize=A4)
    for n in range(3):
        c.setFont("Helvetica", 16)
        for i, line in enumerate(LINES):
            c.drawString(60, 780 - i * 34, f"{line}   [page {n + 1}]")
        c.showPage()
    c.save()
    pdfs["text_3_pages"] = p

    # 2) "Scanned" PDF: each page is a raster photo of a document (tilted, noisy...)
    p = TEST_DIR / "scanned_3_pages.pdf"
    c = canvas.Canvas(str(p), pagesize=A4)
    for name in ("rotated", "photo_rotated_18", "noisy"):
        iw, ih = cv2.imread(str(paths[name])).shape[1::-1]
        scale = min(A4[0] / iw, A4[1] / ih)
        c.drawImage(ImageReader(str(paths[name])), 0, 0, iw * scale, ih * scale)
        c.showPage()
    c.save()
    pdfs["scanned_3_pages"] = p

    # 3) Password-protected, 4) truncated/corrupt, 5) wrong content with .pdf extension
    p = TEST_DIR / "protected.pdf"
    c = canvas.Canvas(str(p), pagesize=A4, encrypt="secret"); c.drawString(100, 700, "secret"); c.showPage(); c.save()
    pdfs["protected"] = p
    (TEST_DIR / "corrupt.pdf").write_bytes(b"%PDF-1.4\n1 0 obj << /Type /Catalog >> garbage")
    pdfs["corrupt"] = TEST_DIR / "corrupt.pdf"
    (TEST_DIR / "not_a_pdf.pdf").write_bytes(b"just some text pretending to be a pdf")
    pdfs["not_a_pdf"] = TEST_DIR / "not_a_pdf.pdf"
    return pdfs


def pdf_tests(paths):
    try:
        pdfs = make_pdfs(paths)
    except ImportError:
        print("\n[PDF tests skipped: install reportlab to generate PDF fixtures]")
        return
    before = {k: sha(p) for k, p in pdfs.items()}
    pipe = DocumentPreprocessor(PreprocessingConfig(output_dir=OUT_DIR))

    print("\nPDF input:")
    for name in ("text_3_pages", "scanned_3_pages"):
        d = pipe.process_file(pdfs[name])
        print(f"  {name:<17} status={d.status} pages={d.page_count} processed={len(d.output_paths)}")
        for pg in d.pages:
            print(f"     page {pg.page_number}: {pg.status:<8} render {pg.original_size} -> {pg.output_size}  "
                  f"deskew {pg.deskew_angle:+.2f} ({pg.deskew_method})  {Path(pg.output_path).name}")

    for name in ("protected", "corrupt", "not_a_pdf"):
        d = pipe.process_file(pdfs[name])
        print(f"  {name:<17} status={d.status}: {d.error}")
    d = pipe.process_file(TEST_DIR / "missing.pdf")
    print(f"  {'missing':<17} status={d.status}: {d.error}")

    # Page limit: 3-page PDF with a limit of 2
    d = DocumentPreprocessor(PreprocessingConfig(output_dir=OUT_DIR, pdf_max_pages=2,
                             output_suffix="_limit")).process_file(pdfs["text_3_pages"])
    print(f"  page limit 2      status={d.status} processed={len(d.pages)} warnings={d.warnings}")

    # Image files still work through process_file, and process() redirects PDFs
    d = pipe.process_file(paths["clear"]); print(f"  image via process_file: {d.status}, pages={d.page_count}")
    print("  process() on a PDF ->", pipe.process(pdfs["text_3_pages"]).error)
    print("  PDFs unchanged:", before == {k: sha(p) for k, p in pdfs.items()})


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def ink_ratio(img) -> float:
    return float((img < 128).mean())


def main():
    for d in (TEST_DIR, OUT_DIR):
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir()

    paths = {}
    for name, img in make_cases().items():
        paths[name] = TEST_DIR / f"{name}.png"
        cv2.imwrite(str(paths[name]), img)
    cv2.imwrite(str(TEST_DIR / "tiff_case.tiff"), make_clear())
    paths["tiff_case"] = TEST_DIR / "tiff_case.tiff"
    cv2.imwrite(str(TEST_DIR / "jpg_case.jpg"), make_clear())
    paths["jpg_case"] = TEST_DIR / "jpg_case.jpg"

    before = {k: sha(p) for k, p in paths.items()}
    cfg_adaptive = PreprocessingConfig(output_dir=OUT_DIR)
    cfg_otsu = PreprocessingConfig(output_dir=OUT_DIR, threshold_method="otsu", output_suffix="_otsu")
    cfg_blur = PreprocessingConfig(output_dir=OUT_DIR, enable_sharpen=True, output_suffix="_sharp")

    print(f"{'case':<22}{'method':<10}{'status':<9}{'deskew':>8}{'size':>14}{'ink%':>7}")
    for name, p in paths.items():
        for label, cfg in (("adaptive", cfg_adaptive), ("otsu", cfg_otsu)):
            r = DocumentPreprocessor(cfg).process(p)
            out = cv2.imread(r.output_path, 0) if r.success else None
            print(f"{name:<22}{label:<10}{r.status:<9}{r.deskew_angle:>8}{str(r.output_size):>14}"
                  f"{ink_ratio(out)*100:>7.2f}" if r.success else f"{name:<22}{label:<10}{r.error}")
    r = DocumentPreprocessor(cfg_blur).process(paths["blurry"])
    print(f"{'blurry':<14}{'adp+sharp':<10}{r.status:<9}{r.deskew_angle:>8}")

    # --- Deskew accuracy: rotated page had a true tilt of 7 deg ----------
    g = cv2.imread(str(paths["rotated"]), 0)
    est = estimate_skew_angle(g, cfg_adaptive)
    print(f"\nDeskew check: true tilt 7.0 deg, correction found {est:.2f} deg")
    straight = cv2.imread(str(OUT_DIR / "rotated_processed.png"), 0)
    resid = estimate_skew_angle(straight, cfg_adaptive)
    print(f"Residual skew after correction: {resid:.2f} deg")

    # --- Large-angle photo cases: correction found vs. true tilt -----------
    print("\nLarge-tilt photo checks (correction should be the OPPOSITE of the tilt):")
    for name, true_tilt in (("photo_rotated_18", -18.0), ("photo_rotated_plus25", 25.0)):
        g = cv2.imread(str(paths[name]), 0)
        est = estimate_skew_angle(g, cfg_adaptive)
        out = cv2.imread(str(OUT_DIR / f"{name}_processed.png"), 0)
        print(f"  {name:<22} tilt {true_tilt:+.1f}  correction {est:+.2f}  residual {estimate_skew_angle(out, cfg_adaptive):+.2f}")

    # --- Manual controls ------------------------------------------------
    r = DocumentPreprocessor(PreprocessingConfig(output_dir=OUT_DIR, manual_rotation=90,
                             enable_deskew=False, output_suffix="_rot90")).process(paths["clear"])
    print(f"Manual 90 deg: size {r.original_size} -> {r.output_size} (width/height swapped), applied {r.steps_applied[:2]}")
    r = DocumentPreprocessor(PreprocessingConfig(output_dir=OUT_DIR, deskew_manual_angle=-7.0,
                             output_suffix="_manual")).process(paths["rotated"])
    print(f"Manual angle -7: applied {r.deskew_angle} via {r.deskew_method}")

    # --- Originals untouched? -------------------------------------------
    after = {k: sha(p) for k, p in paths.items()}
    print("Originals unchanged:", before == after)

    # --- Invalid inputs ---------------------------------------------------
    (TEST_DIR / "empty.png").write_bytes(b"")
    (TEST_DIR / "fake.png").write_bytes(b"this is not an image")
    (TEST_DIR / "notes.txt").write_text("hello")
    print("\nInvalid input handling:")
    for bad in ("missing.png", "empty.png", "fake.png", "notes.txt"):
        r = DocumentPreprocessor(cfg_adaptive).process(TEST_DIR / bad)
        print(f"  {bad:<12} -> {r.status}: {r.error}")

    # --- Toggle check -----------------------------------------------------
    r = DocumentPreprocessor(PreprocessingConfig(output_dir=OUT_DIR, enable_deskew=False,
                             enable_binarization=False, enable_speckle_removal=False, output_suffix="_toggle")).process(paths["rotated"])
    pdf_tests(paths)

    print("\nToggle test  applied:", r.steps_applied, "\n             skipped:", r.steps_skipped)


if __name__ == "__main__":
    main()
