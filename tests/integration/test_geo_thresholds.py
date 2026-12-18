"""Isolated internal allowance. The live variant never caches vendor data."""
from typing import Any

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from tests.conftest import make_helpers
from tests.unit.test_enforcement_proxy import policy_doc

BASE = "https://api.geoapify.com"


def sweep(client: TestClient, admin: dict[str, str], cache: bool) -> None:
    lg = make_helpers(client, admin)
    rules = [{"when": "quota_pct >= 95", "action": "shed",
              "params": {"priorities": ["batch"], "services": ["partner-widget"]}}]
    if cache:
        rules.append({"when": "quota_pct >= 80", "action": "enable_cache",
                      "params": {"ttl_seconds": 60}})
    lid = lg.activate(policy_doc(
        "geoapify", BASE, billing={"daily_quota": 100, "internal_allowance": {"daily": 20}},
        legal_invariants={"max_cache_ttl_seconds": 60 if cache else 0},
        enforcement_rules=rules))
    search = lg.key(service="search-service")
    partner = lg.key(service="partner-widget")
    batch = lg.key(service="analytics-batch", priority="batch")
    meters = client.app.state.lg.meters

    def call(key: str, text: str) -> Any:
        return lg.call(key, "/v1/geocode/search", vendor="geoapify",
                       params={"text": text, "limit": 1})

    # Advance only the isolated counter, without sending warm-up traffic.
    for _ in range(16):
        meters.record_request("geoapify")
    first = call(search, "Times Square, NYC")
    assert first.status_code == 200
    if cache:
        assert first.headers["x-lg-cache"] == "MISS"
        assert call(search, "Times Square, NYC").headers["x-lg-cache"].startswith("HIT")
    else:
        assert "x-lg-cache" not in first.headers
    for _ in range(2):
        meters.record_request("geoapify")
    assert meters.snapshot("geoapify").daily_used == 19
    for key in (batch, partner):
        assert call(key, "Brooklyn").status_code == 503
    assert call(search, "Manhattan").status_code == 200
    assert meters.snapshot("geoapify").daily_used == 20
    assert call(search, "Queens").status_code == 403
    response = client.post(f"/api/licenses/{lid}/limit-behavior", headers=admin, json={
        "mode": "allow_overage", "overage_cap_pct": 5, "reason": "isolated threshold check"})
    assert response.status_code == 200
    assert call(search, "Queens").status_code == 200
    denied = call(search, "Bronx")
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "LICENSE_OVERAGE_CAP_REACHED"
    assert meters.snapshot("geoapify").daily_used == 21


def test_thresholds(client_with_double: TestClient, admin: dict[str, str]) -> None:
    make_helpers(client_with_double, admin).vendor("geoapify", BASE)
    sweep(client_with_double, admin, True)
    usage = client_with_double.get("/api/usage", headers=admin).json()
    assert sorted(row["service"] for row in usage if row["status_code"] == 503) == [
        "analytics-batch", "partner-widget"]
    assert sum(row["outcome"] == "forwarded" for row in usage) == 3


@pytest.mark.network
def test_live_thresholds(real_client: TestClient, admin: dict[str, str], register: Any) -> None:
    secret = dotenv_values(".env", interpolate=False).get("LG_TEST_GEOAPIFY_KEY")
    if not secret:
        pytest.skip("Geoapify credential unavailable")
    register(real_client, slug="geoapify", base_url=BASE, auth_style="query",
             auth_name="apiKey", api_key=secret)
    sweep(real_client, admin, False)
