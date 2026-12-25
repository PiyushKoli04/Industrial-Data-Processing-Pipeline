from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

PACKAGES = [
    "flask",
    "pydantic",
    "pydantic_settings",
    "fitz",
    "cv2",
    "PIL",
    "pytesseract",
    "liteparse",
    "pandas",
    "openpyxl",
    "httpx",
]


def package_status(name: str) -> tuple[bool, str]:
    """Check whether a Python module is importable and return a status tuple."""
    found = importlib.util.find_spec(name) is not None
    return found, "installed" if found else "missing"


def find_ocr_binary() -> Path | None:
    """Locate the configured Tesseract executable, or return None on failure."""
    try:
        from config import load_settings
        from services.ocr import find_tesseract

        return find_tesseract(load_settings().tesseract_cmd)
    except Exception:
        return None


def ocr_report(binary: Path | None) -> tuple[bool, bool]:
    """Print Tesseract version, path and language data status."""
    if binary is None:
        print("  [WARN] Tesseract not found. Set TESSERACT_CMD in .env.")
        return False, False

    print(f"  [OK  ] executable: {binary}")
    try:
        version = subprocess.run(
            [str(binary), "--version"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        first_line = (version.stdout or version.stderr or "").splitlines()
        print(f"  [OK  ] version: {first_line[0].strip() if first_line else 'unknown'}")
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"  [FAIL] could not run Tesseract: {exc}")
        return False, False

    try:
        languages = subprocess.run(
            [str(binary), "--list-langs"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        output = f"{languages.stdout}\n{languages.stderr}"
        language_ok = "eng" in {part.strip() for part in output.splitlines()}
        print(f"  [{'OK  ' if language_ok else 'MISS'}] language data: eng")
        return True, language_ok
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"  [FAIL] could not list languages: {exc}")
        return True, False


def main() -> int:
    """Run environment, OCR, application, and asset checks and print a setup report."""
    print("DocuSheet setup check")
    print("=" * 48)

    core_ok = True
    print(f"Python: {sys.version.split()[0]} at {sys.executable}")
    if sys.version_info < (3, 10):
        print("  ERROR: Python 3.10 or newer is required.")
        core_ok = False

    print("\nPython packages")
    all_packages = True
    for package in PACKAGES:
        found, detail = package_status(package)
        marker = "OK  " if found else "MISS"
        print(f"  [{marker}] {package:<20} {detail}")
        if not found:
            all_packages = False
        if not found and package in {"flask", "pydantic", "pydantic_settings"}:
            core_ok = False

    print("\nOCR engine")
    binary = find_ocr_binary()
    tesseract_runs, language_ok = ocr_report(binary)
    tesseract_ok = tesseract_runs and language_ok

    print("\nHandwriting OCR")
    ocria_ok = False
    try:
        from services.ocr import ocria_model_status

        ocria_ok, ocria_detail = ocria_model_status()
        print(f"  [{'OK  ' if ocria_ok else 'INFO'}] OCRia-nano: {ocria_detail}")
    except Exception as exc:  # pragma: no cover - setup diagnostics
        print(f"  [INFO] OCRia-nano: unavailable ({exc})")

    print("\nApplication")
    try:
        from app import create_app

        app = create_app()
        with app.app_context():
            from routes.api import health_snapshot

            snapshot = health_snapshot()
        print("  [OK  ] app factory, database and storage")
        print(f"  [INFO] overall status: {snapshot['status']}")
        for check in snapshot["checks"]:
            print(f"         {check['status']:<8} {check['label']}: {check['detail']}")
        if snapshot["status"] == "error":
            core_ok = False
    except Exception as exc:  # pragma: no cover - setup diagnostics
        print(f"  [FAIL] app factory: {exc}")
        core_ok = False

    font = ROOT / "static" / "fonts" / "Outfit-Variable.ttf"
    print("\nOffline assets")
    print(f"  [{'OK  ' if font.exists() else 'FAIL'}] bundled font: {font.name}")
    if not font.exists():
        core_ok = False

    if not core_ok:
        result = "needs attention"
    elif all_packages and (tesseract_ok or ocria_ok):
        result = "ready"
    else:
        result = "core ready; ingestion/OCR dependencies are incomplete"
    print(f"\nResult: {result}")
    return 0 if core_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
