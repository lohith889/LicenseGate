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


def test_evening_tools() -> None:
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        page = _open(browser, [])
        page.set_viewport_size({"width": 375, "height": 850})
        responses = {
            "plan": {**PLAN, "holidays": {"status": "ok", "data": {"names": ["Test holiday"]}}},
            "currency": {"status": "ok", "data": {"rates": {"EUR": 0.9}, "date": "2026-12-25"}},
            "concierge": {"status": "ok", "data": "Dinner then jazz", "pii_removed": True},
            "peak-search": {"status": "ok", "calls": [{"ok": True, "status": 200}],
                            "venues": ["Test hall"]},
        }
        page.route("http://tt.test/api/**", lambda r: r.fulfill(
            json=responses[r.request.url.split("?")[0].split("/")[-1]]))
        page.fill("#day", "2026-12-25")
        page.click("#plan-btn")
        page.get_by_text("Test holiday", exact=False).wait_for()
        page.click("#fx button")
        page.get_by_text("45.00 EUR", exact=False).wait_for()
        page.fill("#question", "An evening out")
        page.click("#ask button")
        page.get_by_text("Dinner then jazz", exact=False).wait_for()
        page.click("#peak-search-btn")
        page.get_by_text("Test hall", exact=False).wait_for()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        browser.close()


def _assets(page: Any) -> None:
    files = {f"http://tt.test/static/{p.relative_to(PAGE.parent).as_posix()}": p
             for p in PAGE.parent.rglob("*") if p.is_file()}
    page.route("http://tt.test/static/**", lambda r: r.fulfill(path=files[r.request.url]))


def _open(browser: Any, calls: list[str]) -> Any:
    page = browser.new_page()
    _assets(page)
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
        page.evaluate("document.fonts.ready")
        assert page.evaluate("getComputedStyle(document.body).backgroundColor") == "rgb(235, 237, 236)"
        assert page.evaluate("document.fonts.check('800 20px \"Big Shoulders\"')")  # inlined font loaded
        assert page.locator(".ticket img").count() >= 8
        page.wait_for_function(  # the first row's photos load from /static/img
            "[...document.querySelectorAll('.row:first-child .ticket img')].slice(0, 8)"
            ".every(i => i.complete && i.naturalWidth > 0)")
        for width in (1440, 820, 375, 360):
            page.set_viewport_size({"width": width, "height": 900})
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.locator("#restaurants button").first.click()
        assert page.input_value("#r-restaurant") == "Cafe One"
        assert len(calls) == 1
        browser.close()


TRACK_STATE = "getComputedStyle(document.querySelector('.track')).animationPlayState"


def test_ticket_strip_pauses_on_hover() -> None:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = _open(browser, [])
        page.mouse.move(0, 0)
        assert page.evaluate(TRACK_STATE) == "running"
        box = page.locator(".tickets").bounding_box()  # tickets move, so hover by position
        assert box
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        assert page.evaluate(TRACK_STATE) == "paused"
        browser.close()


def test_ticket_strip_does_not_move_with_reduced_motion() -> None:
    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = _open(browser, [])
        page.emulate_media(reduced_motion="reduce")
        assert page.evaluate(
            "getComputedStyle(document.querySelector('.track')).animationName") == "none"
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
        _assets(page)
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
        status = page.text_content("#plan-status") or ""  # inside a closed <details>: not rendered
        assert "location: ok" in status and "restaurants: ok" in status, status
        assert page.locator("#restaurants li").count() >= 1
        assert page.inner_text("#attribution").strip() != ""
        browser.close()
