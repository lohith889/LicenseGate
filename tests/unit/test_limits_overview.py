"""Unit tests for the console limits-overview cost-savings and 100% alert API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from tests.conftest import make_helpers
from tests.unit.test_enforcement_proxy import policy_doc

HDR = {"x-lg-console": "1"}
BASE = "https://localhost"


def _login_admin(client: TestClient, token: str) -> None:
    r = client.post(f"{BASE}/api/console/login", json={"token": token, "name": "ops"}, headers=HDR)
    assert r.status_code == 200, r.text


def test_limits_overview_reports_savings_and_100pct_alert(
    client_with_double: TestClient, admin: dict[str, str], settings: object
) -> None:
    lg = make_helpers(client_with_double, admin)
    url = "https://api.venues.example.test"
    lg.vendor("venues", url)
    lg.activate(policy_doc(
        "venues", url,
        billing={"meter": "requests", "daily_quota": 5, "hard_cap": False,
                 "overage_per_1k_usd": 50.0},  # $0.05 per call
        legal_invariants={"max_cache_ttl_seconds": 60, "allowed_environments": ["prod"]},
        enforcement_rules=[
            {"when": "quota_pct >= 80", "action": "enable_cache", "params": {"ttl_seconds": 60}},
            {"when": "quota_pct >= 80", "action": "shed", "params": {"services": ["analytics-batch"]}},
        ],
        on_limit={"mode": "require_approval"},
    ))
    batch_k = lg.key(team="data", service="analytics-batch", priority="batch")
    search_k = lg.key(team="discovery", service="search-service", priority="standard")

    # Fill 4/5 (80%)
    for i in range(4):
        assert lg.call(search_k, f"/v/{i}", vendor="venues").status_code == 200
    # 1 shed call at 80%
    assert lg.call(batch_k, "/trends", vendor="venues").status_code == 503
    # 1 cache MISS (5/5 = 100%) + 1 repeat... wait: do repeat BEFORE hitting 5th call?
    assert lg.call(search_k, "/same", vendor="venues").status_code == 200  # 5/5 = 100%
    # At 100%, require_approval blocks with 403
    assert lg.call(search_k, "/after", vendor="venues").status_code == 403

    tok = settings.admin_token.get_secret_value()  # type: ignore[attr-defined]
    _login_admin(client_with_double, tok)
    rows = client_with_double.get(f"{BASE}/api/console/limits-overview", headers=HDR).json()
    item = next(x for x in rows if x["vendor"] == "venues")
    assert item["used"] == 5 and item["quota"] == 5 and item["pct"] == 100.0
    assert item["needs_attention"] is True
    assert item["shed_count"] == 1
    assert item["blocked_count"] == 1
    assert item["saved_by_shed_usd"] == 0.05
    assert item["saved_by_limit_usd"] == 0.05
    assert item["total_saved_usd"] == 0.10
