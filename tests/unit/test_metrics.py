from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient

from tests.unit.test_enforcement_proxy import policy_doc


def test_metrics_need_admin_and_expose_counts_only(
        client_with_double: TestClient, lg: Any, admin: dict[str, str]) -> None:
    assert client_with_double.get("/metrics").status_code == 401
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 10,
                                           "hard_cap": True}), mode="observe")
    key = lg.key()
    lg.call(key, "/a")
    r = client_with_double.get("/metrics", headers=admin)
    assert r.status_code == 200 and "text/plain" in r.headers["content-type"]
    assert "lg_requests_total{" in r.text and "lg_policies_loaded 1" in r.text
    assert 'lg_vendor_quota_pct{vendor="geo"}' in r.text
    assert key not in r.text and "lg_prod_" not in r.text  # no virtual key material
