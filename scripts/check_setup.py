from __future__ import annotations

import importlib.util
import shutil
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
    "pandas",
    "openpyxl",
]


def package_status(name: str) -> tuple[bool, str]:
    found = importlib.util.find_spec(name) is not None
    return found, "installed" if found else "missing"


def main() -> int:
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

    print("\nOCR binary")
    tesseract = shutil.which("tesseract")
    common = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")
    tesseract_ok = bool(tesseract or common.exists())
    if tesseract:
        print(f"  [OK  ] tesseract at {tesseract}")
    elif common.exists():
        print(f"  [OK  ] tesseract at {common} (set TESSERACT_CMD)")
    else:
        print("  [WARN] Tesseract not found. Required before Phase 1 OCR.")

    print("\nApplication")
    try:
        from app import create_app

        app = create_app()
        with app.app_context():
            from routes.api import health_snapshot

            snapshot = health_snapshot()
        print(f"  [OK  ] app factory, database and storage")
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
    elif all_packages and tesseract_ok:
        result = "ready for Phase 1"
    else:
        result = "Phase 0 ready; Phase 1 dependencies are incomplete"
    print(f"\nResult: {result}")
    return 0 if core_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
