"""Headless UI verification for the Phase 2 review, export and template flow.

This script starts its own Flask server against a temporary data directory, so it
does not modify the checked-in database or upload folders:

    python scripts/ui_check_phase2.py

It uses the installed Chrome channel, so no Playwright browser download is
needed. Screenshots are written to docs/screenshots/.
"""

from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

from openpyxl import load_workbook
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import create_app  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
PORT = 5057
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


def run_check(app_errors: list[str], tmp: Path) -> None:
    """Exercise upload, review, editing, template saving, and export in headless Chrome."""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-gpu", "--no-sandbox"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        attach_console_checks(page, app_errors)

        page.goto(BASE + "/", wait_until="networkidle")
        no_horizontal_overflow(page)
        page.set_input_files(
            "#file-input", str(ROOT / "fixtures" / "digital_invoice_multipage.pdf")
        )
        expect(page.locator("#start-upload")).to_be_visible(timeout=15_000)
        page.click("#start-upload")
        page.wait_for_url("**/jobs/*", timeout=120_000)
        expect(page.locator("[data-job-status='review']")).to_have_count(1)
        expect(page.locator(".detail-header__badges")).to_contain_text("Invoice")

        page.click("text=Review & export")
        page.wait_for_url("**/review", timeout=30_000)
        expect(page.locator("[data-review-page] .detail-header__badges")).to_contain_text(
            "Invoice"
        )
        expect(page.locator("[data-preview]")).to_contain_text(
            "Extracted data", timeout=30_000
        )
        expect(page.locator("[data-schema-status]")).to_contain_text(
            "Suggested by", timeout=15_000
        )
        expect(page.locator("[data-advanced-panel]")).to_be_hidden()
        expect(page.locator("[data-approve-export]")).to_be_visible()
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "review-desktop.png"), full_page=True)

        # Advanced holds the editor and corrections. Saving approves the schema.
        page.click("[data-toggle-advanced]")
        expect(page.locator(".schema-sheet").first).to_be_visible(timeout=30_000)
        page.locator("[data-save-schema]").click()
        expect(page.locator("[data-schema-note]")).to_contain_text(
            "Schema approved", timeout=15_000
        )
        expect(page.locator(".preview-sheet").first).to_be_visible()
        assert page.locator(".preview-sheet").count() >= 2

        # Preview values with a source box jump back to the page highlight.
        source_cell = page.locator("[data-preview-source]").first
        source_cell.click()
        expect(page.locator("[data-review-highlight]").first).to_be_visible()

        invoice = page.locator(
            '[data-field-key="invoice_no"] [data-field-input]'
        ).first
        invoice.fill("9001")
        page.locator("[data-field-editor] [data-save-records]").click()
        expect(page.locator("[data-save-note]")).to_contain_text(
            "Corrections saved", timeout=15_000
        )
        expect(page.locator(".preview-sheet").first).to_contain_text("9001")

        page.locator("[data-save-schema]").click()
        expect(page.locator("[data-schema-note]")).to_contain_text(
            "Schema approved", timeout=15_000
        )

        page.once("dialog", lambda dialog: dialog.accept("Invoice review template"))
        page.locator("[data-save-template]").click()
        expect(page.locator("#toast-region")).to_contain_text(
            "Template saved", timeout=15_000
        )
        expect(page.locator("[data-template-hint]")).to_be_visible(timeout=15_000)
        expect(page.locator("[data-template-hint]")).to_contain_text("match")
        expect(page.locator("[data-template-select]")).to_contain_text("suggested")

        with page.expect_download(timeout=60_000) as download_info:
            page.locator("[data-export-workbook]").first.click()
        download = download_info.value
        downloaded = tmp / "export.xlsx"
        download.save_as(downloaded)
        workbook = load_workbook(downloaded)
        try:
            assert "Extracted data" in workbook.sheetnames
            assert "Table 1" in workbook.sheetnames
            data = workbook["Extracted data"]
            headers = [cell.value for cell in data[1]]
            column = headers.index("Invoice No") + 1
            value = data.cell(row=2, column=column).value
            assert value == "9001" and isinstance(value, str), value
        finally:
            workbook.close()

        review_url = page.url

        page.goto(BASE + "/templates", wait_until="networkidle")
        expect(page.get_by_text("Invoice review template")).to_be_visible()
        expect(page.locator(".template-card")).to_have_count(1)
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "templates-desktop.png"), full_page=True)

        page.set_viewport_size({"width": 390, "height": 900})
        page.goto(review_url, wait_until="networkidle")
        expect(page.locator(".preview-sheet").first).to_be_visible(timeout=30_000)
        expect(page.locator("[data-schema-status]")).to_contain_text("approved")
        expect(page.locator("[data-advanced-panel]")).to_be_hidden()
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "review-mobile.png"), full_page=True)
        browser.close()


def main() -> int:
    """Start a temporary Flask server and run the Phase 2 UI verification suite."""
    tmp_root = Path(tempfile.mkdtemp(prefix="docu-sheet-ui-phase2-"))
    app = create_app(
        {
            "TESTING": False,
            "SECRET_KEY": "ui-check-phase2",
            "DATA_DIR": str(tmp_root / "data"),
            "MAX_UPLOAD_MB": 50,
            "RUN_JOBS_SYNC": True,
            "TESSERACT_CMD": "",
        }
    )
    server = make_server("127.0.0.1", PORT, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    errors: list[str] = []
    try:
        run_check(errors, tmp_root)
    except Exception as exc:  # noqa: BLE001 - verification harness
        errors.append(f"{type(exc).__name__}: {exc}")
    finally:
        server.shutdown()
        thread.join(timeout=5)

    if errors:
        print("Phase 2 UI check failed:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print("Phase 2 UI check passed: upload, review, edit, export and template.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
