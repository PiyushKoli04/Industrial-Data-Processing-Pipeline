"""Headless UI verification for Phase 3 type detection and unknown routing.

    python scripts/ui_check_phase3.py

The script starts its own Flask server against a temporary data directory. It
checks a known invoice, an unknown rotated scan, the manual-schema fallback and
the mobile layout. Screenshots are written to docs/screenshots/.
"""

from __future__ import annotations

import os
import sys
import tempfile
import threading
from pathlib import Path

from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from app import create_app  # noqa: E402
from services.ocr import find_tesseract  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
PORT = 5058
BASE = f"http://127.0.0.1:{PORT}"


def attach_console_checks(page, errors: list[str]) -> None:
    """Record browser console and page errors into the errors list."""
    def record(message) -> None:
        """Capture console error messages into the errors list."""
        if message.type == "error":
            errors.append(f"console: {message.text}")

    page.on("console", record)
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))


def no_horizontal_overflow(page) -> None:
    """Assert that the page has no horizontal scrolling overflow."""
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"horizontal overflow: {overflow}px"


def upload(page, file_name: str) -> None:
    """Upload a fixture file and wait for its job workspace to reach review status."""
    page.goto(BASE + "/", wait_until="networkidle")
    page.set_input_files("#file-input", str(ROOT / "fixtures" / file_name))
    expect(page.locator("#start-upload")).to_be_visible(timeout=15_000)
    page.click("#start-upload")
    page.wait_for_url("**/jobs/*", timeout=120_000)
    expect(page.locator("[data-job-status='review']")).to_have_count(1, timeout=120_000)


def run_check(app_errors: list[str]) -> None:
    """Verify known-type detection, unknown-type routing, and manual schema fallback."""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-gpu", "--no-sandbox"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        attach_console_checks(page, app_errors)

        # Known type: the embedded-text invoice needs no OCR.
        upload(page, "digital_invoice_multipage.pdf")
        expect(page.locator(".detail-header__badges")).to_contain_text("Invoice")
        no_horizontal_overflow(page)

        page.click("text=Review & export")
        page.wait_for_url("**/review", timeout=30_000)
        expect(page.locator("[data-preview]")).to_contain_text(
            "Extracted data", timeout=30_000
        )
        expect(page.locator("[data-review-page] .detail-header__badges")).to_contain_text(
            "Invoice"
        )
        expect(page.locator(".classification-hint")).to_have_count(0)
        expect(page.locator("[data-advanced-panel]")).to_be_hidden()
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "phase3-invoice-desktop.png"), full_page=True)

        # Unknown type: a rotated attendance sheet with no supported type.
        upload(page, "rotated_scan.png")
        expect(page.locator(".detail-header__badges")).to_contain_text("Unknown type")

        page.click("text=Review & export")
        page.wait_for_url("**/review", timeout=30_000)
        expect(page.locator("[data-review-page] .detail-header__badges")).to_contain_text(
            "Unknown type"
        )
        expect(page.locator(".classification-hint")).to_be_visible(timeout=10_000)
        expect(page.locator(".classification-hint")).to_contain_text(
            "Type not recognised"
        )
        page.click("[data-toggle-advanced]")
        expect(page.locator("[data-advanced-panel]")).to_be_visible()
        expect(page.locator(".schema-sheet").first).to_be_visible(timeout=30_000)
        assert page.locator("[data-schema-column]").count() >= 2

        # Unknown types still flow through the manual schema and export path.
        page.locator("[data-save-schema]").click()
        expect(page.locator("[data-schema-note]")).to_contain_text(
            "Schema approved", timeout=15_000
        )
        with page.expect_download(timeout=60_000) as download_info:
            page.locator("[data-approve-export]").click()
        download = download_info.value
        downloaded = Path(tempfile.mkdtemp(prefix="docu-sheet-ui-phase3-")) / "unknown.xlsx"
        download.save_as(downloaded)
        workbook = load_workbook(downloaded)
        try:
            assert "Extracted data" in workbook.sheetnames
        finally:
            workbook.close()

        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "phase3-unknown-desktop.png"), full_page=True)

        page.set_viewport_size({"width": 390, "height": 900})
        page.reload(wait_until="networkidle")
        expect(page.locator(".classification-hint")).to_be_visible(timeout=30_000)
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "phase3-unknown-mobile.png"), full_page=True)
        browser.close()


def main() -> int:
    """Start a temporary Flask server and run the Phase 3 UI verification suite."""
    tesseract_cmd = os.environ.get("TESSERACT_CMD", "")
    if find_tesseract(tesseract_cmd) is None:
        print("Phase 3 UI check skipped: Tesseract is not installed.")
        return 0

    tmp_root = Path(tempfile.mkdtemp(prefix="docu-sheet-ui-phase3-"))
    app = create_app(
        {
            "TESTING": False,
            "SECRET_KEY": "ui-check-phase3",
            "DATA_DIR": str(tmp_root / "data"),
            "MAX_UPLOAD_MB": 50,
            "RUN_JOBS_SYNC": True,
            "TESSERACT_CMD": tesseract_cmd,
        }
    )
    server = make_server("127.0.0.1", PORT, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    errors: list[str] = []
    try:
        run_check(errors)
    except Exception as exc:  # noqa: BLE001 - verification harness
        errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        server.shutdown()
        thread.join(timeout=5)

    if errors:
        print("Phase 3 UI check failed:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(
        "Phase 3 UI check passed: invoice type, unknown routing, manual schema "
        "fallback and mobile layout."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
