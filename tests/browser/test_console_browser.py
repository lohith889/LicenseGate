"""Drives the real console in a real Chrome over TLS (local CA, throwaway database and secrets).

Skipped when Playwright, Chrome or the built frontend (``npm run build`` in frontend/) is missing.
Only the browser is told to accept the throwaway test certificate; the gate itself is unchanged.
"""

from __future__ import annotations

import secrets
import shutil
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from cryptography.fernet import Fernet
from pydantic import SecretStr
from scripts.make_local_ca import make_ca, make_leaf

from app.config import Settings
from app.db.models import License
from app.main import create_app
from tests.conftest import BASE, double_factory
from tests.doubles.vendor import EchoVendor
from tests.unit.test_enforcement_proxy import policy_doc

playwright = pytest.importorskip("playwright.sync_api")
ROOT = Path(__file__).resolve().parents[2]
pytestmark = pytest.mark.skipif(
    not (ROOT / "frontend" / "dist" / "index.html").is_file()
    or not (shutil.which("chrome") or Path(
        "C:/Program Files/Google/Chrome/Application/chrome.exe").is_file()),
    reason="needs frontend/dist and Google Chrome")


@pytest.fixture
def gate(tmp_path: Path) -> Iterator[dict[str, Any]]:
    settings = Settings(
        database_url=f"sqlite:///{tmp_path / 'lg.db'}", master_key=Fernet.generate_key().decode(),
        key_hmac_secret=secrets.token_urlsafe(32), admin_token=secrets.token_urlsafe(32),
        viewer_token=SecretStr(secrets.token_urlsafe(16)),
        reviewer_token=SecretStr(secrets.token_urlsafe(16)), _env_file=None)
    ca_cert, ca_key = make_ca(tmp_path)
    leaf = make_leaf(tmp_path, "gate.lg.localhost", ca_cert, ca_key)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    app = create_app(settings, client_factory=double_factory(EchoVendor()))
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="warning", ssl_certfile=str(leaf),
        ssl_keyfile=str(tmp_path / "gate.lg.localhost-key.pem")))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 15
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    trusted = ssl.create_default_context(cafile=str(tmp_path / "root-ca.pem"))
    url = f"https://localhost:{port}"
    admin = {"authorization": f"Bearer {settings.admin_token.get_secret_value()}"}
    with httpx.Client(base_url=url, verify=trusted, headers=admin) as api:
        assert api.post("/api/vendors", json={"slug": "geo", "base_url": BASE}).status_code == 201
        key = api.post("/api/keys", json={"team": "product", "service": "web-bff",
                                          "env": "prod"}).json()["key"]
        for _ in range(12):
            assert api.get("/proxy/geo/x", headers={"x-lg-key": key}).status_code == 200
        with app.state.lg.sessions() as db:
            db.add(License(
                vendor_slug="geo", version=1, status="draft", archetype="hard_quota",
                policy=policy_doc("geo", billing={"meter": "requests", "daily_quota": 5,
                                                  "hard_cap": True}),
                field_meta={}, confirmed_fields=[], acknowledged_warnings=[],
                validator_snapshot=[], source_sha256="0" * 64, source_excerpt="",
                created_by="seed", created_at="2026-12-18T00:00:00+00:00",
                updated_at="2026-12-18T00:00:00+00:00"))
            db.commit()
    yield {"key": key, "trusted": trusted, "url": url, "tokens": {"viewer": settings.viewer_token.get_secret_value(),
                                  "reviewer": settings.reviewer_token.get_secret_value(),
                                  "admin": settings.admin_token.get_secret_value()},
           "shots": tmp_path, "app": app}
    server.should_exit = True
    thread.join(timeout=10)


def test_console_in_chrome(gate: dict[str, Any]) -> None:
    from playwright.sync_api import expect, sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(channel="chrome")
        page = browser.new_context(ignore_https_errors=True).new_page()
        errors: list[str] = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        expect.set_options(timeout=10000)

        def sign_in(role: str, name: str) -> None:
            page.goto(gate["url"] + "/console/")
            page.get_by_label("Console token").fill(gate["tokens"][role])
            page.get_by_label("Your name").fill(name)
            page.get_by_role("button", name="Continue").click()
            expect(page.get_by_role("button", name="Sign out")).to_be_visible()

        def sign_out() -> None:
            page.get_by_role("button", name="Sign out").click()
            expect(page.get_by_role("heading", name="Sign in")).to_be_visible()

        try:
            # viewer: sees traffic, no key or review tools
            page.goto(gate["url"] + "/console/")
            page.get_by_label("Console token").fill(gate["tokens"]["viewer"])
            page.get_by_label("Your name").fill("Vera Smith")
            page.get_by_role("button", name="Continue").click()
            expect(page.get_by_role("alert")).to_contain_text("No spaces")
            page.get_by_label("Your name").fill(" vera-smith ")
            page.get_by_role("button", name="Continue").click()
            expect(page.get_by_role("heading", name="Quota outlook")).to_be_visible()
            assert page.get_by_role("button", name="Keys").count() == 0
            assert page.get_by_role("button", name="Proxy flow").count() == 0
            page.get_by_role("button", name="Traffic").click()
            expect(page.get_by_text("/x").first).to_be_visible()
            assert page.locator("tbody tr").count() == 12
            # a new request appears in the open feed within the poll interval plus a margin
            started = time.time()
            r = httpx.get(gate["url"].replace("localhost", "127.0.0.1") + "/proxy/geo/x", headers={"x-lg-key": gate["key"]},
                          verify=gate["trusted"])
            assert r.status_code == 200
            expect(page.locator("tbody tr")).to_have_count(13)
            delay = time.time() - started
            print(f"feed delay from request to visible row: {delay:.2f} s")
            assert delay < 2.5, delay
            page.screenshot(path=str(gate["shots"] / "viewer-traffic.png"))
            sign_out()

            # reviewer: replay, submit and approve; cannot activate
            sign_in("reviewer", "alice")
            page.get_by_role("button", name="Policies").click()
            page.get_by_role("button", name="Open").click()
            page.get_by_role("button", name="Run replay").click()
            expect(page.get_by_text("would refuse 8")).to_be_visible()
            page.get_by_role("button", name="Submit for review").click()
            expect(page.get_by_text("in_review").first).to_be_visible()
            page.get_by_role("button", name="Approve").click()
            expect(page.get_by_text("approved").first).to_be_visible()
            assert page.get_by_role("button", name="Activate and enforce").count() == 0
            page.screenshot(path=str(gate["shots"] / "reviewer-policy.png"))
            sign_out()

            # admin: activates, changes the limit behavior, issues and rotates a key
            sign_in("admin", "carol")
            page.get_by_role("button", name="Policies").click()
            page.get_by_role("button", name="Open").first.click()
            page.get_by_role("button", name="Activate and enforce").click()
            expect(page.get_by_text("active · enforce")).to_be_visible()
            page.get_by_placeholder("Reason (required)").first.fill("browser test")
            page.get_by_role("button", name="Apply").click()
            expect(page.get_by_text("Done.")).to_be_visible()
            page.get_by_role("button", name="Keys").click()
            page.get_by_placeholder("team").fill("platform")
            page.get_by_placeholder("service").fill("batch-job")
            page.get_by_role("button", name="Issue key").click()
            expect(page.get_by_text("shown once")).to_be_visible()
            page.get_by_role("button", name="I have stored it").click()
            page.once("dialog", lambda d: d.accept())
            page.get_by_role("row", name="batch-job").get_by_role("button", name="Rotate").click()
            expect(page.get_by_text("shown once")).to_be_visible()
            page.screenshot(path=str(gate["shots"] / "admin-keys.png"))
            page.get_by_role("button", name="Overview").click()
            page.get_by_role("button", name="Verify audit chains").click()
            expect(page.get_by_text("Verified").first).to_be_visible()
            page.evaluate("document.fonts.ready")
            tabs = page.locator(".sidebar nav button")
            assert tabs.count() >= 6
            for width in (360, 820, 1440):
                page.set_viewport_size({"width": width, "height": 900})
                for tab in tabs.all():
                    tab.click()
                    name = tab.inner_text()
                    expect(tab).to_have_class("on")
                    assert tab.evaluate("el => el.offsetHeight <= 60"), (name, width)
                    if name == "Overview":
                        page.get_by_label("Group stats").select_option("vendors")
                        expect(page.locator(".gbar-track").first).to_be_visible()
                        page.get_by_label("Group stats").select_option("services")
                        for view in ("Meters", "Reconciliation", "Forecast & Savings"):
                            page.get_by_role("button", name=view, exact=True).click()
                    if name == "Proxy flow":
                        selector = page.get_by_label("Filter by virtual key")
                        selector.select_option(index=1)
                        expect(page.locator(".proxy-path")).to_contain_text("Key #")
                        expect(page.locator(".route-map")).to_have_count(2)
                        expect(page.locator(".route-map:not(.network) .out .route-node")).to_have_count(1)
                        page.locator(".network .out .route-node").first.click()
                        page.get_by_role("button", name="Replay network path").click()
                        page.get_by_text("Follow latest across all APIs").click()
                        expect(page.locator(".route-key").first).to_contain_text("••••")
                        page.locator(".route-team").first.click()
                        expect(page.locator(".route-map path.selected").first).to_be_attached()
                        page.get_by_role("button", name="Replay path").click()
                        page.get_by_role("button", name="Follow latest").click()
                        selector.select_option("all")
                        page.locator("summary").click()
                        expect(page.get_by_text("TT_KEY_ROUTE")).to_be_visible()
                    if name == "Traffic":
                        for mode in ("Latency", "Volume"):
                            page.get_by_role("button", name=mode, exact=True).click()
                            chart = page.locator(".chart-svg")
                            expect(chart).to_be_visible()
                            page.wait_for_function("""() => {
                                const svg = document.querySelector('.chart-svg')
                                return Math.abs(svg.viewBox.baseVal.width - svg.clientWidth) < 2
                            }""", timeout=3000)
                            assert chart.evaluate("""svg => [...svg.querySelectorAll('text')].every(t => {
                                const b = t.getBBox()
                                return b.x >= -1 && b.x + b.width <= svg.viewBox.baseVal.width + 1
                            })"""), (name, mode, width)
                            chart.locator("circle").last.hover(force=True)
                            expect(page.locator(".chart-tip")).to_be_visible()
                    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth"), (name, width)
                    assert not page.locator("svg path[d*='NaN'], svg [cx='NaN']").count()
        except Exception:
            page.screenshot(path=str(gate["shots"] / "failure.png"))
            print("screenshots in", gate["shots"])
            raise
        finally:
            browser.close()
        assert not errors, errors
