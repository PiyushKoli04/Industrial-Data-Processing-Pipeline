"""Headless UI verification for Phase 4 schema suggestions and approval.

    python scripts/ui_check_phase4.py

The script starts its own Flask server against a temporary data directory. It
checks that an offline rules suggestion loads into Simple mode as a clean
output preview before approval, that the advanced editor stays behind the
Advanced toggle, that Approve & Export approves and downloads in one click,
that the approved schema can become a template, and that Settings reports the
offline default. Screenshots are written to docs/screenshots/.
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
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from app import create_app  # noqa: E402

SHOTS = ROOT / "docs" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)
PORT = 5059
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
    """Verify Phase 4 schema suggestions, approval, export, template reuse, and settings."""
    with sync_playwright() as p:
        browser = p.chromium.launch(
            channel="chrome",
            headless=True,
            args=["--disable-gpu", "--no-sandbox"],
        )
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        attach_console_checks(page, app_errors)

        # An embedded-text invoice needs no OCR and always has mapped sources.
        upload(page, "digital_invoice.pdf")
        page.click("text=Review & export")
        page.wait_for_url("**/review", timeout=30_000)
        review_url = page.url

        # Simple mode previews the clean suggestion before approval.
        expect(page.locator("[data-preview]")).to_be_visible(timeout=30_000)
        expect(page.locator("[data-preview]")).to_contain_text("Extracted data")
        expect(page.locator("[data-preview]")).to_contain_text("1042")
        expect(page.locator("[data-preview]")).to_contain_text("Notebook")
        expect(page.locator("[data-preview]")).not_to_contain_text("Column 2")
        expect(page.locator("[data-schema-status]")).to_contain_text(
            "Suggested by built-in rules"
        )
        expect(page.locator("[data-schema-status]")).to_contain_text("not approved yet")
        expect(page.locator("[data-advanced-panel]")).to_be_hidden()
        expect(page.locator("[data-approve-export]")).to_be_visible()
        expect(page.locator("[data-approve-export]")).to_contain_text("Approve & Export")
        expect(page.locator("[data-approval-note]")).to_contain_text("One click approves")
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "phase4-review-suggested.png"), full_page=True)

        # Advanced reveals the full editor and the corrections workspace.
        page.click("[data-toggle-advanced]")
        expect(page.locator("[data-toggle-advanced]")).to_have_attribute(
            "aria-expanded", "true"
        )
        expect(page.locator("[data-advanced-panel]")).to_be_visible()
        expect(page.locator(".schema-sheet").first).to_be_visible(timeout=30_000)
        expect(page.locator("[data-field-editor]")).to_be_visible()
        expect(page.locator("[data-schema-note]")).to_contain_text(
            "Suggestion loaded", timeout=15_000
        )
        headers = page.locator('input[data-bind="header"]').evaluate_all(
            "els => els.map(el => el.value)"
        )
        assert "Invoice No" in headers, headers
        assert "Invoice Date" in headers, headers
        assert "Item" in headers, headers

        # The advanced export button is blocked until the schema is approved.
        page.locator("[data-export-workbook]").first.click()
        expect(page.locator("#toast-region")).to_contain_text(
            "Save & approve the schema before exporting.", timeout=10_000
        )

        # Hiding Advanced leaves Simple mode ready for the one-click flow.
        page.click("[data-toggle-advanced]")
        expect(page.locator("[data-advanced-panel]")).to_be_hidden()
        expect(page.locator("[data-toggle-advanced]")).to_have_attribute(
            "aria-expanded", "false"
        )

        # One click approves the suggestion as-is and downloads the workbook.
        with page.expect_download(timeout=60_000) as download_info:
            page.locator("[data-approve-export]").click()
        download = download_info.value
        downloaded = (
            Path(tempfile.mkdtemp(prefix="docu-sheet-ui-phase4-")) / "invoice.xlsx"
        )
        download.save_as(downloaded)
        workbook = load_workbook(downloaded)
        try:
            assert workbook.sheetnames[:2] == ["Extracted data", "Table 1"]
            rows = list(workbook["Table 1"].iter_rows(values_only=True))
            assert "Column 2" not in rows[0], rows[0]
        finally:
            workbook.close()
        expect(page.locator("[data-schema-status]")).to_contain_text(
            "Schema approved as suggested", timeout=15_000
        )
        expect(page.locator("[data-approve-export]")).to_contain_text(
            "Export Excel", timeout=5_000
        )
        expect(page.locator(".preview-sheet").first).to_contain_text("1042")
        page.screenshot(path=str(SHOTS / "phase4-review-approved.png"), full_page=True)

        # Reloading keeps the approval status and hides Advanced again.
        page.reload(wait_until="networkidle")
        expect(page.locator("[data-schema-status]")).to_contain_text(
            "Schema approved as suggested", timeout=30_000
        )
        expect(page.locator("[data-schema-note]")).to_contain_text(
            "Approved schema loaded", timeout=15_000
        )
        expect(page.locator("[data-advanced-panel]")).to_be_hidden()
        expect(page.locator("[data-preview]")).to_contain_text("1042")

        # Saving a template approves the current schema first and reuses it.
        page.click("[data-toggle-advanced]")
        expect(page.locator("[data-advanced-panel]")).to_be_visible()
        page.once("dialog", lambda dialog: dialog.accept("Phase 4 invoice template"))
        page.locator("[data-save-template]").click()
        expect(page.locator("#toast-region")).to_contain_text(
            "Template saved from the approved schema.", timeout=30_000
        )
        page.goto(BASE + "/templates", wait_until="networkidle")
        expect(page.locator("body")).to_contain_text("Phase 4 invoice template")

        # Settings reports the offline rules default and text exclusion.
        page.goto(BASE + "/settings", wait_until="networkidle")
        expect(page.locator("body")).to_contain_text("Rules · built-in")
        expect(page.locator("body")).to_contain_text("Excluded")
        expect(page.locator("body")).to_contain_text("Standard by default")
        page.screenshot(path=str(SHOTS / "phase4-settings.png"), full_page=True)

        # The approved review page stays usable at mobile width.
        page.set_viewport_size({"width": 390, "height": 900})
        page.goto(review_url, wait_until="networkidle")
        expect(page.locator("[data-schema-status]")).to_contain_text(
            "Schema approved as suggested", timeout=30_000
        )
        expect(page.locator("[data-preview]")).to_contain_text("1042")
        expect(page.locator("[data-advanced-panel]")).to_be_hidden()
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "phase4-review-mobile.png"), full_page=True)
        browser.close()


def main() -> int:
    """Start a temporary Flask server and run the Phase 4 UI verification suite."""
    tmp_root = Path(tempfile.mkdtemp(prefix="docu-sheet-ui-phase4-"))
    app = create_app(
        {
            "TESTING": False,
            "SECRET_KEY": "ui-check-phase4",
            "DATA_DIR": str(tmp_root / "data"),
            "MAX_UPLOAD_MB": 50,
            "RUN_JOBS_SYNC": True,
            "TESSERACT_CMD": "",
            "SCHEMA_SUGGESTER": "rules",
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
        print("Phase 4 UI check failed:")
        for error in errors:
            print(f"  - {error}")
        return 1
    print(
        "Phase 4 UI check passed: simple preview, advanced toggle, one-click "
        "approve & export, template reuse, settings and mobile layout."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
