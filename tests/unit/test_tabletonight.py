"""TableTonight through a real gate in the test process.

Vendors are answered by a test-only router (tests/doubles style). The JSON bodies are shape
fixtures of the vendors' documented formats, used only to test wiring: every call must carry a
virtual key, never a vendor key, and one vendor failing must not hide the others.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from apps.tabletonight.app import create_app as create_tt
from apps.tabletonight.app import scrub
from apps.tabletonight.gate import GateClient
from fastapi.testclient import TestClient

from app.main import create_app
from tests.conftest import double_factory

SHAPES: dict[str, Any] = {
    "calendarific.com": lambda r: {"response": {"holidays": [
        {"name": "Example holiday", "date": {"iso": "2026-07-04"}}]}},
    "api.geoapify.com": lambda r: {"features": [{"properties": (
        {"lat": 40.7, "lon": -74.0, "country_code": "us"} if "geocode" in r.url.path
        else {"name": "Cafe", "lat": 40.71, "lon": -74.01, "address_line2": "1 Main St"})}]},
    "api.maps.freeroute.org": lambda r: {"durations": [[0, 125.5], [125.5, 0]]},
    "api.openweathermap.org": lambda r: {"main": {"temp": 20.0}},
    "api.frankfurter.dev": lambda r: [{"date": "2026-07-01", "base": "USD", "quote": "EUR", "rate": 0.9}],
    "api.tickets.dev": lambda r: {"events": []},
    "api.resend.com": lambda r: {"id": "email-1"},
    "api.groq.com": lambda r: {"choices": [{"message": {"content": "Go to the park."}}]},
}
VENDORS = {"freeroute": "https://api.maps.freeroute.org",
           "calendarific": "https://calendarific.com",
           "geoapify": "https://api.geoapify.com", "openweather": "https://api.openweathermap.org",
           "frankfurter": "https://api.frankfurter.dev", "resend": "https://api.resend.com",
           "groq": "https://api.groq.com", "tickets-dev": "https://api.tickets.dev"}


@pytest.fixture
def stack(settings: Any, admin: dict[str, str]) -> Any:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        shape = SHAPES.get(request.url.host)
        if shape is None:
            return httpx.Response(404)
        return httpx.Response(200, json=shape(request))

    gate = create_app(settings, client_factory=double_factory(
        SimpleNamespace(transport=httpx.MockTransport(handler))))  # type: ignore[arg-type]
    with TestClient(gate, base_url="https://gate.lg.localhost") as gc:
        for slug, base in VENDORS.items():
            gc.post("/api/vendors", headers=admin, json={
                "slug": slug, "base_url": base, "auth_style": "header", "auth_name": "x-vendor",
                "api_key": f"VENDOR-SECRET-{slug}"})
        keys = {}
        for role, service in (("search", "search-service"), ("planner", "planner-service"),
                              ("notify", "notify-service"), ("concierge", "concierge-service")):
            keys[role] = gc.post("/api/keys", headers=admin, json={
                "team": "t", "service": service, "env": "prod"}).json()["key"]
        keys["events"] = keys["search"]
        keys["holidays"] = keys["search"]
        keys["route"] = keys["planner"]
        yield SimpleNamespace(client=gc, keys=keys, seen=seen,
                              app=TestClient(create_tt(GateClient("https://x", keys,
                                                                  http_client=gc))))


def test_holidays(stack: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert stack.app.get("/api/plan?date=2026-02-30").status_code == 422
    assert not stack.seen
    plan = stack.app.get("/api/plan?date=2026-07-04").json()
    assert plan["holidays"]["data"] == {"is_national_holiday": True, "names": ["Example holiday"]}
    assert "Calendarific" in str(plan["attribution"])
    req, = [r for r in stack.seen if r.url.host == "calendarific.com"]
    assert req.url.path == "/api/v2/holidays"
    assert dict(req.url.params) == {"country": "US", "year": "2026", "month": "7",
                                    "day": "4", "type": "national"}
    assert not stack.app.get("/api/plan?date=2026-07-05").json()["holidays"]["data"]["names"]
    monkeypatch.setitem(SHAPES, "calendarific.com", lambda r: {})
    plan = stack.app.get("/api/plan?date=2026-07-04").json()
    assert plan["holidays"]["code"] == "INVALID_HOLIDAYS"
    assert plan["weather"]["status"] == "ok"


def test_plan_goes_through_the_gate_with_virtual_keys_only(stack: Any) -> None:
    r = stack.app.get("/api/plan", params={"city": "New York City"}).json()
    assert r["location"]["status"] == "ok"
    assert r["holidays"]["status"] == "not_requested"
    assert all(req.url.host != "calendarific.com" for req in stack.seen)
    assert r["route"]["data"]["walking_seconds"] == [125.5]
    events, = [req for req in stack.seen if req.url.host == "api.tickets.dev"]
    assert events.url.path == "/v1/events"
    assert dict(events.url.params) == {"query": "New York", "pageSize": "10"}
    request, = [req for req in stack.seen if req.url.host == "api.maps.freeroute.org"]
    assert request.method == "POST" and request.url.path == "/v1/matrix/foot-walking"
    assert json.loads(request.content) == {
        "locations": [[-74.0, 40.7], [-74.01, 40.71]], "metrics": ["duration"]}
    assert r["restaurants"]["data"][0]["name"] == "Cafe"
    assert r["weather"]["data"]["main"]["temp"] == 20.0
    assert r["events"]["status"] == "ok"  # the double answers; a real key is not needed here
    assert "Geoapify" in r["attribution"][0]
    sent = {req.url.host for req in stack.seen}
    assert {"api.geoapify.com", "api.openweathermap.org"} <= sent
    # the vendor key is injected by the gate; the app never had it
    assert all(req.headers["x-vendor"].startswith("VENDOR-SECRET-") for req in stack.seen)
    assert "VENDOR-SECRET" not in json.dumps(r)


@pytest.mark.parametrize("values", [[], [[0, 1]], [[0, -1], [-1, 0]],
                                    [[0, "bad"], ["bad", 0]], [[0, 1, 2], [1, 0, 3]]])
def test_bad_matrix(stack: Any, monkeypatch: pytest.MonkeyPatch, values: Any) -> None:
    monkeypatch.setitem(SHAPES, "api.maps.freeroute.org", lambda r: {"durations": values})
    result = stack.app.get("/api/plan").json()
    assert result["route"]["code"] == "INVALID_MATRIX"
    assert result["restaurants"]["status"] == "ok"


def test_a_vendor_without_a_key_is_reported_not_faked(stack: Any) -> None:
    gate = GateClient("https://x", {"search": stack.keys["search"]}, http_client=stack.client)
    app = TestClient(create_tt(gate))
    assert app.get("/api/plan?date=2026-07-04").json()["holidays"]["status"] == "not_configured"
    r = app.get("/api/plan").json()
    assert r["restaurants"]["status"] == "ok"
    assert r["weather"] == {"status": "not_configured"}
    assert r["events"] == {"status": "not_configured"} and r["route"] == {"status": "not_configured"}


def test_one_vendor_failing_does_not_hide_the_rest(stack: Any, admin: dict[str, str]) -> None:
    stack.client.post("/api/keys/1/revoke", headers=admin)  # the search key
    r = stack.app.get("/api/plan").json()
    assert r["location"] == {"status": "error", "code": "LG_KEY_REVOKED"}
    assert r["weather"]["status"] == "skipped"
    assert stack.app.get("/api/currency", params={"to": "EUR"}).json()["status"] == "ok"


def test_reservation_sends_email_and_concierge_strips_personal_data(stack: Any) -> None:
    r = stack.app.post("/api/reserve", json={
        "name": "Ann", "email": "ann@example.com", "restaurant": "Cafe", "party": 2,
        "time": "19:30"}).json()
    assert r["confirmation"]["status"] == "ok"
    mail = next(req for req in stack.seen if req.url.host == "api.resend.com")
    assert json.loads(mail.content)["to"] == ["ann@example.com"]
    a = stack.app.post("/api/concierge", json={
        "message": "Dinner for me, ann@example.com, call +1 212 555 0100"}).json()
    assert a["data"] == "Go to the park." and a["pii_removed"] is True
    ai = next(req for req in stack.seen if req.url.host == "api.groq.com")
    sent = ai.content.decode()
    assert "ann@example.com" not in sent and "555" not in sent
    assert stack.app.post("/api/reserve", json={
        "name": "A", "email": "bad", "restaurant": "C", "party": 2, "time": "x"}
    ).status_code == 422


def test_scrub_and_https_only() -> None:
    assert scrub("mail a.b@c.io now") == "mail [email] now"
    with pytest.raises(ValueError):
        GateClient("http://gate", {})


def test_currency_v2(stack: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    assert stack.app.get("/api/currency?to=eur").json() == {
        "status": "ok", "data": {"amount": 1, "date": "2026-07-01", "base": "USD",
                                 "rates": {"EUR": 0.9}}}
    req, = stack.seen
    assert req.url.path == "/v2/rates"
    assert dict(req.url.params) == {"base": "USD", "quotes": "EUR", "providers": "ecb"}
    row = {"base": "USD", "date": "2026-07-01", "quote": "EUR", "rate": 0.9}
    for payload in ([], {}, [row, row], [{**row, "quote": "GBP"}], [{**row, "rate": -1}]):
        monkeypatch.setitem(SHAPES, "api.frankfurter.dev", lambda r, data=payload: data)
        assert stack.app.get("/api/currency").json()["code"] == "INVALID_RATE"
