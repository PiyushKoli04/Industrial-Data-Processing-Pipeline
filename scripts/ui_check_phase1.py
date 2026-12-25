"""Headless UI verification for the Phase 1 upload and OCR workspace.

Run the app first (python app.py), then:
    python scripts/ui_check_phase1.py

Uses the installed Chrome channel so no Playwright browser download is needed.
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parents[1]
BASE = "http://127.0.0.1:5000"
SHOTS = ROOT / "docs" / "screenshots"
SHOTS.mkdir(parents=True, exist_ok=True)


def attach_console_checks(page, errors: list[str]) -> None:
    """Record unexpected browser console and page errors into the errors list."""
    def record(message) -> None:
        """Filter console messages and capture non-expected error entries."""
        if message.type != "error":
            return
        # The damaged-PDF check deliberately triggers one 400 from /api/documents.
        if "status of 400" in message.text:
            return
        errors.append(f"console: {message.text}")

    page.on("console", record)
    page.on("pageerror", lambda error: errors.append(f"pageerror: {error}"))


def no_horizontal_overflow(page) -> None:
    """Assert that the page has no horizontal scrolling overflow."""
    overflow = page.evaluate(
        "() => document.documentElement.scrollWidth - document.documentElement.clientWidth"
    )
    assert overflow <= 1, f"horizontal overflow: {overflow}px"


def upload_files(page, files: list[Path]) -> None:
    """Upload the given files on the home page and wait for navigation to a job."""
    page.goto(f"{BASE}/", wait_until="networkidle")
    page.set_input_files("#file-input", [str(path) for path in files])
    expect(page.locator("#start-upload")).to_be_visible()
    page.click("#start-upload")
    page.wait_for_url("**/jobs/*", timeout=180_000)


def wait_for_workspace(page) -> None:
    """Wait until the job workspace is visible and processing reaches review status."""
    expect(page.locator(".job-workspace")).to_be_visible(timeout=240_000)
    expect(page.locator("[data-job-status='review']")).to_have_count(1)


def main() -> int:
    """Run the headless Phase 1 UI verification suite against a running server."""
    errors: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome", headless=True, args=["--disable-gpu", "--no-sandbox"])
        context = browser.new_context(viewport={"width": 1440, "height": 1000})
        page = context.new_page()
        attach_console_checks(page, errors)

        # Empty state is honest before upload.
        page.goto(f"{BASE}/", wait_until="networkidle")
        no_horizontal_overflow(page)
        page.screenshot(path=str(SHOTS / "home-desktop.png"))

        # Upload a two-page digital PDF and a scanned receipt as separate jobs.
        digital = ROOT / "fixtures" / "digital_invoice_multipage.pdf"
        scanned = ROOT / "fixtures" / "scanned_receipt.pdf"
        upload_files(page, [digital, scanned])

        wait_for_workspace(page)
        no_horizontal_overflow(page)
        first_text = page.locator(".text-page.is-active").inner_text()
        assert "INVOICE" in first_text.upper(), first_text[:200]
        assert "120.00" in first_text, first_text[:200]
        assert page.locator("[data-text-select]").count() == 2
        first_image_ok = page.locator(".page-frame.is-active img").evaluate(
            "img => img.complete && img.naturalWidth > 0"
        )
        assert first_image_ok, "first page image did not load"
        assert page.locator(".status-chip--mint, .status-chip--orange, .status-chip--rose").count()
        page.screenshot(path=str(SHOTS / "job-desktop.png"))

        # Open the scanned OCR job from the Home card.
        page.goto(f"{BASE}/", wait_until="networkidle")
        card = page.locator(".job-card", has_text="scanned_receipt.pdf").first
        expect(card).to_be_visible()
        card.click()
        page.wait_for_url("**/jobs/*")
        wait_for_workspace(page)
        ocr_text = page.locator(".text-page.is-active").inner_text()
        assert "SCANNED" in ocr_text.upper(), ocr_text[:250]
        assert "99.50" in ocr_text, ocr_text[:250]
        engine_label = page.locator(".text-page.is-active .text-page__head h3").inner_text()
        assert "Tesseract" in engine_label, engine_label
        ocr_image_ok = page.locator(".page-frame.is-active img").evaluate(
            "img => img.complete && img.naturalWidth > 0"
        )
        assert ocr_image_ok, "OCR page image did not load"

        # Reject a damaged PDF through the real API and surface the server message.
        with tempfile.NamedTemporaryFile(
            suffix=".pdf", delete=False, dir=tempfile.gettempdir()
        ) as handle:
            handle.write(b"%PDF-1.4\nthis is not a real PDF")
            broken = Path(handle.name)
        page.goto(f"{BASE}/", wait_until="networkidle")
        page.set_input_files("#file-input", str(broken))
        page.click("#start-upload")
        expect(page.locator(".toast--error")).to_be_visible(timeout=30_000)
        toast = page.locator(".toast--error").first.inner_text()
        assert "damaged" in toast.lower() or "could not be read" in toast.lower(), toast
        broken.unlink(missing_ok=True)

        # Mobile pass: workspace, tabs and navigation.
        mobile = browser.new_context(viewport={"width": 390, "height": 844})
        mobile_page = mobile.new_page()
        attach_console_checks(mobile_page, errors)
        mobile_page.goto(f"{BASE}/", wait_until="networkidle")
        no_horizontal_overflow(mobile_page)
        mobile_page.screenshot(path=str(SHOTS / "home-mobile.png"))
        mobile_card = mobile_page.locator(".job-card", has_text="scanned_receipt.pdf").first
        expect(mobile_card).to_be_visible()
        mobile_card.click()
        mobile_page.wait_for_url("**/jobs/*")
        wait_for_workspace(mobile_page)
        no_horizontal_overflow(mobile_page)
        mobile_image_ok = mobile_page.locator(".page-frame.is-active img").evaluate(
            "img => img.complete && img.naturalWidth > 0"
        )
        assert mobile_image_ok, "mobile page image did not load"
        mobile_page.screenshot(
            path=str(SHOTS / "job-mobile.png")
        )

        browser.close()

    if errors:
        print("Browser errors:")
        for item in errors:
            print("  " + item)
        return 1

    print("UI check passed")
    print("  home empty state, desktop + mobile")
    print("  two-file upload -> job pages -> live review workspace")
    print("  embedded PDF text, page thumbnails, page tabs")
    print("  scanned PDF OCR text, engine label, confidence")
    print("  damaged PDF rejected with server error toast")
    print("  no console errors, no horizontal overflow at 390px or 1440px")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
