from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.analytics.forecaster import forecast
from app.analytics.headers import HeaderMonitor, counters
from app.compiler.schema import LicensePolicy
from app.proxy.meters import MeterStore
from app.proxy.policy_engine import compute_metrics
from tests.doubles.vendor import EchoVendor
from tests.unit.test_enforcement_proxy import policy_doc
from tests.unit.test_meters import Clock


def test_known_rate(client_with_double: TestClient, admin: dict[str, str], lg: Any) -> None:
    clock = Clock("2026-12-01T00:00:00+00:00")
    state = client_with_double.app.state.lg
    state.meters = MeterStore(clock)
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": None,
                                          "monthly_quota": 1000,
                                          "internal_allowance": {"monthly": 201},
                                          "hard_cap": True}))
    url = "/api/analytics/forecast/geo"
    assert client_with_double.get(url).status_code == 401
    assert client_with_double.get(url, headers=admin).json()["status"] == "insufficient_history"
    for i in range(101):
        if i:
            clock.t += 8640
        state.meters.record_request("geo")
    result = client_with_double.get(url, headers=admin).json()
    assert result["quota"] == 201
    assert result["days_to_limit"] == pytest.approx(10, rel=0.1)
    assert result["earliest_days"] <= 10 <= result["latest_days"]
    metrics = compute_metrics(state.policies["geo"], state.meters.snapshot("geo"))
    assert metrics["forecast_days_to_limit"] == result["days_to_limit"]
    print(result["earliest_days"], result["days_to_limit"], result["latest_days"])


def test_resets() -> None:
    clock = Clock("2026-12-31T23:55:00+00:00")
    meters = MeterStore(clock)
    for _ in range(6):
        meters.record_request("geo")
        clock.t += 20
    state = meters.snapshot("geo")
    assert forecast(state, 100, "day").status == "reset_first"
    assert forecast(state, 100, "day").days_to_limit is None
    assert forecast(state, 6, "day").days_to_limit == 0
    clock.t += 300
    assert meters.snapshot("geo").month_first is None
    assert forecast(meters.snapshot("geo"), 6, "day").status == "insufficient_history"


@pytest.mark.parametrize("remaining", ["-1", "2.5", "1001", "1,2", "9" * 5000])
def test_bad_headers(remaining: str) -> None:
    assert counters({"x-ratelimit-limit": "1000", "x-ratelimit-remaining": remaining,
                     "x-ratelimit-reset": "100"}, 10, 1) is None


@pytest.mark.parametrize(("limit", "offset", "delta", "expected"), [
    (1000, 0, 11, []),
    (1000, 0, 12, ["SHADOW_USAGE_SUSPECTED"]),
    (1000, 0, 8, ["USAGE_MISMATCH"]),
    (500, 0, 12, []),
    (1000, -3600, 12, []),
])
def test_tolerance_and_alignment(limit: int, offset: int, delta: int, expected: list[str]) -> None:
    clock = Clock()
    store = MeterStore(clock)
    monitor = HeaderMonitor()
    policy = LicensePolicy.model_validate(policy_doc("geo", billing={"daily_quota": 1000}))
    reset = int(clock.t) + store.snapshot("geo").seconds_to_day_reset - 1
    headers = {"x-ratelimit-limit": str(limit), "x-ratelimit-reset": str(reset + offset),
               "x-ratelimit-remaining": "400"}
    assert not monitor.inspect("geo", 1, headers, policy, store, 10)
    for _ in range(10):
        store.record_request("geo")
    headers["x-ratelimit-remaining"] = str(400 - delta)
    assert [f["rule_id"] for f in monitor.inspect("geo", 1, headers, policy, store, 10)] == expected


def test_live_route_reconciliation(client_with_double: TestClient, admin: dict[str, str],
                                   lg: Any, echo_vendor: EchoVendor) -> None:
    clock = Clock()
    st = client_with_double.app.state.lg
    st.meters = MeterStore(clock)
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 1000,
                                           "internal_allowance": {"daily": 10}, "hard_cap": True}))
    key = lg.key()
    reset = int(clock.t) + st.meters.snapshot("geo").seconds_to_day_reset - 1
    echo_vendor.extra_headers = {"Rate-Limit-Limit": "1000", "Rate-Limit-Reset": str(reset),
                                 "Deprecation": "private-text", "Sunset": "private-text"}
    for remaining in (700, 699, 694, 693):
        echo_vendor.extra_headers["Rate-Limit-Remaining"] = str(remaining)
        assert lg.call(key).status_code == 200
        if remaining == 699:
            assert "SHADOW_USAGE" not in client_with_double.get("/api/findings", headers=admin).text
    findings = client_with_double.get("/api/findings", headers=admin).json()
    assert sorted(f["rule_id"] for f in findings) == [
        "SHADOW_USAGE_SUSPECTED", "UPSTREAM_DEPRECATION", "UPSTREAM_SUNSET"]
    assert "private-text" not in str(findings)
    assert next(f for f in findings if f["rule_id"] == "SHADOW_USAGE_SUSPECTED")[
        "source"] == "reconciliation"
    url = "/api/analytics/forecast/geo"
    data = client_with_double.get(url, headers=admin).json()["counters"]
    assert data["vendor_delta"] == 7 and data["proxy_delta"] == 3
    clock.t = reset
    assert client_with_double.get(url, headers=admin).json()["counters"] is None
