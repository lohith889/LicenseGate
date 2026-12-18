"""Measured proxy overhead on this machine (PLAN.md Phase 3 target: p50 under 5 ms; the guard below is looser because runs vary).

Two numbers: the decision step alone (meters + ``decide``), and the whole proxy route against the
in-process vendor double minus the same client's ``/healthz`` baseline. Run with ``-s`` to see them.
"""

from __future__ import annotations

import os
import statistics
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.compiler.schema import LicensePolicy
from app.proxy import router
from app.proxy.meters import MeterStore
from app.proxy.policy_engine import RequestCtx, decide
from tests.unit.test_enforcement_proxy import policy_doc


def _percentiles(samples: list[float]) -> tuple[float, float]:
    ordered = sorted(samples)
    return statistics.median(ordered), ordered[int(len(ordered) * 0.95) - 1]


def test_decision_step_is_well_under_a_millisecond() -> None:
    policy = LicensePolicy.model_validate(policy_doc("geo", enforcement_rules=[
        {"when": "quota_pct >= 80", "action": "alert", "params": {}},
        {"when": "quota_pct >= 80", "action": "enable_cache", "params": {"ttl_seconds": 60}},
        {"when": "quota_pct >= 95", "action": "shed", "params": {"envs": ["dev"]}},
    ], billing={"meter": "requests", "daily_quota": 10_000_000, "hard_cap": True}))
    meters = MeterStore()
    ctx = RequestCtx("geo", "prod", "standard", "t", "s", "GET", "/x")
    samples: list[float] = []
    for _ in range(5000):
        start = time.perf_counter()
        with meters.lock:
            state = meters.snapshot("geo")
            decide(ctx, state, policy)
            meters.record_request("geo")
        samples.append((time.perf_counter() - start) * 1000)
    p50, p95 = _percentiles(samples)
    print(f"\ndecision step: p50={p50:.4f} ms p95={p95:.4f} ms over {len(samples)} calls")
    assert p50 < 1.0


def test_route_overhead_with_an_active_policy(
        client_with_double: TestClient, lg: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """What a caller waits for. The usage-event write runs after the response is sent, so it is
    left out here (TestClient would otherwise wait for it) and its cost is reported separately."""
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 1_000_000,
                                           "hard_cap": True}))
    key = lg.key()
    for _ in range(20):  # warm up
        lg.call(key, "/warm")
        client_with_double.get("/healthz")
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    values = {"ts": "2026-12-18T00:00:00+00:00", "request_id": "r", "vendor_id": 1,
              "virtual_key_id": 1, "team": "t", "service": "s", "env": "prod", "method": "GET",
              "endpoint": "/x", "status_code": 200, "latency_ms": 1, "outcome": "forwarded"}
    writes: list[float] = []
    for _ in range(50):
        start = time.perf_counter()
        router._record(st, values, [])
        writes.append((time.perf_counter() - start) * 1000)
    print(f"\nusage-event write (after the response): p50={statistics.median(writes):.2f} ms")
    monkeypatch.setattr(router, "_record", lambda *a, **k: None)
    routed: list[float] = []
    baseline: list[float] = []
    for i in range(300):
        start = time.perf_counter()
        r = lg.call(key, f"/n{i}")
        routed.append((time.perf_counter() - start) * 1000)
        assert r.status_code == 200
        start = time.perf_counter()
        client_with_double.get("/healthz")
        baseline.append((time.perf_counter() - start) * 1000)
    r50, r95 = _percentiles(routed)
    b50, _ = _percentiles(baseline)
    print(f"proxy route: p50={r50:.2f} ms p95={r95:.2f} ms; /healthz baseline p50={b50:.2f} ms; "
          f"added p50={r50 - b50:.2f} ms (in-process client, SQLite, vendor double)")
    budget = float(os.environ.get("LG_LATENCY_BUDGET_MS", "8"))
    assert r50 - b50 < budget, f"added p50 latency exceeds the {budget} ms budget"
