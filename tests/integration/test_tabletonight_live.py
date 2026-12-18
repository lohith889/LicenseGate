"""TableTonight against REAL vendors through a real gate (Geoapify, OpenWeather, Frankfurter).

Needs LG_TEST_GEOAPIFY_KEY and LG_TEST_OPENWEATHER_KEY (from .env). Ticketmaster and
OpenRouteService have no key yet, so those sections must report not_configured. Resend is not
sent live (it needs a recipient the account may mail).
"""

from __future__ import annotations

import os
from typing import Any

import pytest
from apps.tabletonight.app import create_app as create_tt
from apps.tabletonight.gate import GateClient
from fastapi.testclient import TestClient

pytestmark = pytest.mark.network


@pytest.mark.skipif(not (os.environ.get("LG_TEST_GEOAPIFY_KEY")
                         and os.environ.get("LG_TEST_OPENWEATHER_KEY")),
                    reason="real Geoapify and OpenWeather test keys are needed")
def test_plan_with_real_vendors(real_client: TestClient, admin: dict[str, str]) -> None:
    c = real_client
    for slug, base, extra in (
            ("geoapify", "https://api.geoapify.com", {
                "auth_style": "query", "auth_name": "apiKey",
                "api_key": os.environ["LG_TEST_GEOAPIFY_KEY"]}),
            ("openweather", "https://api.openweathermap.org", {
                "auth_style": "query", "auth_name": "appid",
                "api_key": os.environ["LG_TEST_OPENWEATHER_KEY"]}),
            ("frankfurter", "https://api.frankfurter.dev", {})):
        assert c.post("/api/vendors", headers=admin,
                      json={"slug": slug, "base_url": base, **extra}).status_code == 201
    keys: dict[str, str] = {}
    for role, service in (("search", "search-service"), ("planner", "planner-service")):
        keys[role] = c.post("/api/keys", headers=admin, json={
            "team": "t", "service": service, "env": "prod"}).json()["key"]
    tt = TestClient(create_tt(GateClient("https://x", keys, http_client=c)))
    plan: dict[str, Any] = tt.get("/api/plan", params={"city": "New York City"}).json()
    assert plan["location"]["status"] == "ok", plan["location"]
    assert plan["restaurants"]["status"] == "ok"
    assert plan["restaurants"]["data"], plan["restaurants"]
    assert plan["weather"]["status"] == "ok" and "temp" in plan["weather"]["data"]["main"]
    assert plan["events"] == {"status": "not_configured"}
    assert plan["route"] == {"status": "not_configured"}
    fx = tt.get("/api/currency", params={"to": "EUR"}).json()
    assert fx["status"] == "ok" and fx["data"]["rates"]["EUR"] > 0, fx
    for secret in (os.environ["LG_TEST_GEOAPIFY_KEY"], os.environ["LG_TEST_OPENWEATHER_KEY"]):
        assert secret not in str(plan) + str(fx)
