"""Drives the TableTonight page in real Chrome.

The offline tests serve the real page file at a fake origin and answer ``/api/*`` with test
data, so they check the page's own logic (rendering, escaping, form validation) with no network.
The live test needs the real stack running (gate and TableTonight, default http://localhost:8000);
it loads a real plan and never submits the reservation form, so no email is sent.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any

import httpx
import pytest

playwright = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[2]
PAGE = ROOT / "apps" / "tabletonight" / "static" / "index.html"
CHROME = shutil.which("chrome") or "C:/Program Files/Google/Chrome/Application/chrome.exe"
pytestmark = pytest.mark.skipif(not Path(CHROME).is_file() and not shutil.which("chrome"),
                                reason="needs Google Chrome")

PLAN = {
    "city": "Testville", "date": None,
    "location": {"status": "ok", "data": {"city": "Testville"}},
    "restaurants": {"status": "ok", "data": [
        {"name": "Cafe One"}, {"name": "<img src=x onerror=\"window.pwned=1\">"}]},
    "weather": {"status": "ok", "data": {"main": {"temp": 4.2}, "weather": [{"description": "clear sky"}]}},
    "events": {"status": "ok", "data": {"events": [{"name": "Jazz Night", "venue": {"name": "Blue Hall"}}]}},
    "route": {"status": "ok", "data": {"walking_seconds": [300, 600]}},
    "attribution": ["Geoapify © OpenStreetMap contributors",
                    "Weather data by OpenWeather (https://openweathermap.org)"],
}


def _open(browser: Any, calls: list[str]) -> Any:
    page = browser.new_page()
    page.route("http://tt.test/", lambda r: r.fulfill(
        status=200, content_type="text/html", body=PAGE.read_text(encoding="utf-8")))

    def api(route: Any) -> None:
        calls.append(route.request.url)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(PLAN))

    page.route("http://tt.test/api/**", api)
    page.goto("http://tt.test/")
    return page


def test_page_renders_plan_and_escapes_vendor_text() -> None:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        calls: list[str] = []
        page = _open(browser, calls)
        page.fill("#city", "Testville")
        page.click("#plan-btn")
        page.wait_for_function("document.getElementById('plan-status').textContent.includes('route: ok')")
        assert "4 C, clear sky" in page.inner_text("#weather")
        items = page.locator("#restaurants li").all_inner_texts()
        assert items[0] == "Cafe One (5 min walk)"
        assert items[1].startswith("<img src=x") and "(10 min walk)" in items[1]
        assert page.evaluate("window.pwned") is None  # vendor text was not run as markup
        assert "Jazz Night at Blue Hall" in page.inner_text("#events")
        footer = page.inner_text("#attribution")
        assert "OpenWeather" in footer and "Geoapify" in footer
        assert calls and "city=Testville" in calls[0]
        browser.close()


def test_reservation_form_rejects_a_bad_email_without_calling_the_api() -> None:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        calls: list[str] = []
        page = _open(browser, calls)
        page.fill("#r-name", "Test")
        page.fill("#r-email", "not-an-email")
        page.fill("#r-restaurant", "Cafe One")
        page.click("#reserve-btn")
        page.wait_for_timeout(300)
        assert calls == []  # the browser blocked the submit; /api/reserve was never called
        browser.close()


def test_reservation_form_submits_and_renders_status_without_sending_email() -> None:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        captured: list[dict[str, Any]] = []
        reply: dict[str, Any] = {"id": 42, "confirmation": {"status": "ok", "data": {"id": "stub"}}}
        page = browser.new_page()
        page.route("http://tt.test/", lambda r: r.fulfill(
            status=200, content_type="text/html", body=PAGE.read_text(encoding="utf-8")))

        def reserve(route: Any) -> None:
            captured.append(json.loads(route.request.post_data or "{}"))
            route.fulfill(status=200, content_type="application/json", body=json.dumps(reply))

        page.route("http://tt.test/api/reserve", reserve)
        page.goto("http://tt.test/")
        page.fill("#r-name", "Test Diner")
        page.fill("#r-email", "diner@example.test")
        page.fill("#r-restaurant", "Cafe One")
        page.fill("#r-party", "2")
        page.fill("#r-time", "19:30")
        page.click("#reserve-btn")
        page.wait_for_function("document.getElementById('reserve-status').textContent.includes('42')")
        assert "Reservation 42 requested. A confirmation email was sent." in page.inner_text(
            "#reserve-status")
        assert captured == [{"name": "Test Diner", "email": "diner@example.test",
                             "restaurant": "Cafe One", "party": 2, "time": "19:30"}]

        reply = {"id": 43, "confirmation": {"status": "error", "code": "LG_PII_BLOCKED"}}
        page.click("#reserve-btn")
        page.wait_for_function(
            "document.getElementById('reserve-status').textContent.includes('not sent')")
        assert page.inner_text("#reserve-status") == (
            "Reservation saved, but the confirmation email was not sent.")
        assert len(captured) == 2
        browser.close()


def _live_url() -> str:
    return os.environ.get("TT_URL", "http://localhost:8000")


def _live_up() -> bool:
    try:
        return httpx.get(_live_url() + "/healthz", timeout=3).status_code == 200
    except httpx.HTTPError:
        return False


@pytest.mark.network
@pytest.mark.skipif(not _live_up(), reason="TableTonight is not running")
def test_live_plan_in_chrome_shows_real_sections() -> None:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_page()
        page.goto(_live_url() + "/")
        page.click("#plan-btn")
        page.wait_for_function(
            "document.getElementById('plan-status').textContent.includes('route:')", timeout=90_000)
        status = page.inner_text("#plan-status")
        assert "location: ok" in status and "restaurants: ok" in status, status
        assert page.locator("#restaurants li").count() >= 1
        assert page.inner_text("#attribution").strip() != ""
        browser.close()
