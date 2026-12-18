"""Phase 3 through the real proxy route: observe/enforce, cache, defer, failover, downgrade.

Vendors are the test-only EchoVendor double. Policies are activated through the real submit,
approve and activate endpoints, so the proxy only ever sees approved, active policies.
"""

from __future__ import annotations

import json
import statistics
import time
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.types import Message, Receive, Scope, Send

from app.config import Settings
from app.db.models import AuditEntry, ComplianceFinding, DeferredRequest, UsageEvent
from app.main import create_app
from app.proxy.adapters import FailoverAdapter
from app.proxy.meters import MeterStore
from tests.conftest import BASE, double_factory
from tests.doubles.vendor import EchoVendor


def policy_doc(slug: str, base: str = BASE, **changes: Any) -> dict[str, Any]:
    doc: dict[str, Any] = {
        "vendor": slug, "base_url": base,
        "billing": {"meter": "requests", "daily_quota": 10, "hard_cap": True},
        "legal_invariants": {"allowed_environments": ["dev", "staging", "prod"],
                             "max_cache_ttl_seconds": 600},
        "enforcement_rules": [],
        "on_limit": {"mode": "block"},
    }
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(doc.get(key), dict):
            doc[key] = {**doc[key], **value}
        else:
            doc[key] = value
    return doc


def outcomes(client: TestClient) -> list[str]:
    st = client.app.state.lg  # type: ignore[attr-defined]
    with st.sessions() as s:
        return [e.outcome for e in s.scalars(select(UsageEvent).order_by(UsageEvent.id))]


# ---------- observe versus enforce ----------

def test_observe_mode_logs_the_decision_but_never_refuses(
        client_with_double: TestClient, lg: Any, echo_vendor: EchoVendor) -> None:
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 3,
                                           "hard_cap": True}), mode="observe")
    key = lg.key()
    codes = [lg.call(key, f"/p{i}").status_code for i in range(5)]
    assert codes == [200] * 5 and len(echo_vendor.requests) == 5
    assert any(o.startswith("observed:block") for o in outcomes(client_with_double))


def test_switching_to_enforce_starts_refusing_at_the_limit(
        client_with_double: TestClient, lg: Any, admin: dict[str, str],
        echo_vendor: EchoVendor) -> None:
    lg.vendor("geo")
    lid = lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 3,
                                                 "hard_cap": True}), mode="observe")
    key = lg.key()
    for i in range(4):
        lg.call(key, f"/p{i}")
    client_with_double.post(f"/api/licenses/{lid}/mode", json={"mode": "enforce"}, headers=admin)
    refused = lg.call(key, "/next")
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "LICENSE_QUOTA_EXCEEDED"
    assert refused.headers["x-lg-rule"] == "on_limit:block" and "retry-after" in refused.headers
    assert len(echo_vendor.requests) == 4  # the refused request never reached the vendor


# ---------- cache ----------

def test_cache_starts_at_80_percent_and_hits_do_not_use_quota(
        client_with_double: TestClient, lg: Any, admin: dict[str, str],
        echo_vendor: EchoVendor) -> None:
    lg.vendor("geo")
    rules = [{"when": "quota_pct >= 80", "action": "enable_cache",
              "params": {"ttl_seconds": 300}}]
    lg.activate(policy_doc("geo", enforcement_rules=rules))
    key = lg.key()
    for i in range(8):
        r = lg.call(key, f"/n{i}")
        assert "x-lg-cache" not in r.headers
    miss = lg.call(key, "/same")
    assert miss.headers["x-lg-cache"] == "MISS"
    hit = lg.call(key, "/same")
    assert hit.headers["x-lg-cache"].startswith("HIT; ttl=") and hit.content == miss.content
    assert len(echo_vendor.requests) == 9  # 8 + one MISS; the HIT did not reach the vendor
    meters = client_with_double.get("/api/meters/geo", headers=admin).json()
    assert meters["daily_used"] == 9 and meters["metrics"]["quota_pct"] == 90.0


def test_cache_is_scoped_per_team(lg: Any, echo_vendor: EchoVendor) -> None:
    lg.vendor("geo")
    rules = [{"when": "quota_pct >= 0", "action": "enable_cache", "params": {"ttl_seconds": 300}}]
    lg.activate(policy_doc("geo", enforcement_rules=rules, billing={
        "meter": "requests", "daily_quota": 100, "hard_cap": True}))
    team_a, team_b = lg.key(team="a"), lg.key(team="b")
    lg.call(team_a, "/same")
    assert lg.call(team_a, "/same").headers["x-lg-cache"].startswith("HIT")
    assert lg.call(team_b, "/same").headers["x-lg-cache"] == "MISS"
    assert len(echo_vendor.requests) == 2


def test_forbidden_caching_is_never_served(lg: Any, echo_vendor: EchoVendor) -> None:
    lg.vendor("geo")
    forbidden = {"allowed_environments": ["prod"], "max_cache_ttl_seconds": 0}
    billing = {"meter": "requests", "daily_quota": 100, "hard_cap": True}
    rules = [{"when": "quota_pct >= 0", "action": "enable_cache", "params": {"ttl_seconds": 300}}]
    # a caching rule that contradicts the contract cannot even be approved (LG-E101)
    refused = lg.activate(policy_doc("geo", enforcement_rules=rules, billing=billing,
                                     legal_invariants=forbidden), approval_refused=True)
    assert refused.status_code == 422
    assert refused.json()["error"]["issues"][0]["code"] == "LG-E101"
    # and a compliant policy for the same contract never serves from cache
    lg.activate(policy_doc("geo", billing=billing, legal_invariants=forbidden))
    key = lg.key()
    for _ in range(3):
        assert "x-lg-cache" not in lg.call(key, "/same").headers
    assert len(echo_vendor.requests) == 3


def test_upstream_no_store_is_respected(lg: Any, echo_vendor: EchoVendor) -> None:
    echo_vendor.extra_headers = {"cache-control": "no-store"}
    lg.vendor("geo")
    rules = [{"when": "quota_pct >= 0", "action": "enable_cache", "params": {"ttl_seconds": 300}}]
    lg.activate(policy_doc("geo", enforcement_rules=rules, billing={
        "meter": "requests", "daily_quota": 100, "hard_cap": True}))
    key = lg.key()
    lg.call(key, "/same")
    assert lg.call(key, "/same").headers["x-lg-cache"] == "MISS"
    assert len(echo_vendor.requests) == 2


# ---------- guards ----------

def test_environment_guard_and_rate_ceiling(lg: Any, echo_vendor: EchoVendor) -> None:
    lg.vendor("geo")
    lg.activate(policy_doc("geo", limits={"requests_per_minute": 3},
                           legal_invariants={"allowed_environments": ["prod"],
                                             "max_cache_ttl_seconds": 0}))
    dev = lg.key(env="dev")
    refused = lg.call(dev)
    assert refused.status_code == 403 and refused.json()["error"]["code"] == "LG_ENV_NOT_ALLOWED"
    prod = lg.key(env="prod")
    assert [lg.call(prod, f"/p{i}").status_code for i in range(3)] == [200, 200, 200]
    over = lg.call(prod, "/p4")
    assert over.status_code == 429 and int(over.headers["retry-after"]) >= 1
    assert len(echo_vendor.requests) == 3


def test_shedding_removes_batch_before_standard_and_critical(lg: Any) -> None:
    lg.vendor("geo")
    rules = [{"when": "quota_pct >= 50", "action": "shed", "params": {"priorities": ["batch"]}}]
    lg.activate(policy_doc("geo", enforcement_rules=rules, billing={
        "meter": "requests", "daily_quota": 100, "hard_cap": True}))
    batch, standard = lg.key(priority="batch"), lg.key(priority="standard")
    critical = lg.key(priority="critical")
    for i in range(50):
        lg.call(standard, f"/s{i}")
    assert lg.call(batch).status_code == 503
    assert lg.call(standard, "/ok").status_code == 200
    assert lg.call(critical, "/ok2").status_code == 200


# ---------- operator control of limit behavior ----------

def test_changing_block_to_allow_overage_takes_effect_on_the_next_request(
        client_with_double: TestClient, lg: Any, admin: dict[str, str]) -> None:
    lg.vendor("geo")
    lid = lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 3,
                                                 "hard_cap": False},
                                 on_limit={"mode": "block", "overage_cap_pct": 50,
                                           "acknowledge_block_without_cap": True}))
    key = lg.key()
    assert [lg.call(key, f"/p{i}").status_code for i in range(3)] == [200] * 3
    assert lg.call(key, "/blocked").status_code == 403
    r = client_with_double.post(
        f"/api/licenses/{lid}/limit-behavior", headers={**admin, "x-lg-actor": "ops"},
        json={"mode": "allow_overage", "overage_cap_pct": 50, "reason": "launch day"})
    assert r.status_code == 200, r.text
    assert lg.call(key, "/after").status_code == 200  # the very next request
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    with st.sessions() as s:
        actions = [a.action for a in s.scalars(select(AuditEntry))]
    assert "license.limit_behavior_changed" in actions


def test_limit_behavior_change_needs_a_reason_and_passes_the_validator(
        client_with_double: TestClient, lg: Any, admin: dict[str, str]) -> None:
    lg.vendor("geo")
    lid = lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 3,
                                                 "hard_cap": False},
                                 on_limit={"mode": "require_approval"}))
    url = f"/api/licenses/{lid}/limit-behavior"
    r = client_with_double.post(url, headers=admin, json={"mode": "defer", "reason": " "})
    assert r.json()["error"]["code"] == "LG_REASON_REQUIRED"
    r = client_with_double.post(url, headers=admin, json={"mode": "allow_overage",
                                                          "reason": "x"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "LG_LIMIT_BEHAVIOR_REJECTED"
    codes = {i["code"] for i in r.json()["error"]["issues"]}
    assert "LG-E113" in codes  # overage without a cap is refused


def test_time_boxed_override_applies_then_clears(
        client_with_double: TestClient, lg: Any, admin: dict[str, str]) -> None:
    lg.vendor("geo")
    lid = lg.activate(policy_doc(
        "geo", billing={"meter": "requests", "daily_quota": 2, "hard_cap": False},
        on_limit={"mode": "block", "overage_cap_pct": 100, "acknowledge_block_without_cap": True,
                  "override": {"allowed": True, "max_duration_minutes": 30,
                               "requires_reason": True}}))
    key = lg.key()
    lg.call(key, "/a")
    lg.call(key, "/b")
    assert lg.call(key, "/c").status_code == 403
    url = f"/api/licenses/{lid}/override"
    too_long = client_with_double.post(url, headers=admin, json={
        "mode": "allow_overage", "minutes": 31, "reason": "incident"})
    assert too_long.json()["error"]["code"] == "LG_OVERRIDE_INVALID"
    no_reason = client_with_double.post(url, headers=admin, json={
        "mode": "allow_overage", "minutes": 10, "reason": ""})
    assert no_reason.json()["error"]["code"] == "LG_REASON_REQUIRED"
    ok = client_with_double.post(url, headers=admin, json={
        "mode": "allow_overage", "minutes": 10, "reason": "incident 4411"})
    assert ok.status_code == 200
    assert lg.call(key, "/d").status_code == 200
    assert client_with_double.delete(url, headers=admin).status_code == 200
    assert lg.call(key, "/e").status_code == 403


# ---------- defer ----------

def test_defer_queues_encrypted_then_replays_after_the_window_resets(
        client_with_double: TestClient, lg: Any, admin: dict[str, str],
        echo_vendor: EchoVendor) -> None:
    clock = [datetime(2026, 12, 18, 10, 0, tzinfo=UTC).timestamp()]
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    st.meters = MeterStore(lambda: clock[0])
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 2,
                                           "hard_cap": True}, on_limit={"mode": "defer"},
                           ops={"criticality": "critical"},
                           legal_invariants={"pii_allowed": True}))  # deferral test, not PII
    key = lg.key()
    lg.call(key, "/a")
    lg.call(key, "/b")
    secret_body = {"to": "customer@example.com", "subject": "Your reservation"}
    queued = lg.call(key, "/emails", method="POST", json=secret_body)
    assert queued.status_code == 202 and queued.json()["deferred"] is True
    assert len(echo_vendor.requests) == 2  # nothing reached the vendor yet

    with st.sessions() as s:
        row = s.scalars(select(DeferredRequest)).one()
        assert b"customer@example.com" not in row.body_enc  # sealed at rest
        row.due_at = "2020-01-01T00:00:00+00:00"
        s.commit()
    still = client_with_double.post("/api/deferred/drain", headers=admin).json()
    assert still == {"sent": 0, "still_deferred": 1, "failed": 0}  # same day, quota still full

    clock[0] += 86400  # the window resets
    with st.sessions() as s:
        s.scalars(select(DeferredRequest)).one().due_at = "2020-01-01T00:00:00+00:00"
        s.commit()
    done = client_with_double.post("/api/deferred/drain", headers=admin).json()
    assert done == {"sent": 1, "still_deferred": 0, "failed": 0}
    sent = echo_vendor.requests[-1]
    assert json.loads(sent.content) == secret_body and sent.method == "POST"
    listing = client_with_double.get("/api/deferred?status=sent", headers=admin).json()
    assert len(listing) == 1 and listing[0]["result_status"] == 200


def test_a_deferred_request_is_not_sent_after_its_key_is_revoked(
        client_with_double: TestClient, lg: Any, admin: dict[str, str],
        echo_vendor: EchoVendor) -> None:
    clock = [datetime(2026, 12, 18, 10, 0, tzinfo=UTC).timestamp()]
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    st.meters = MeterStore(lambda: clock[0])
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 1,
                                           "hard_cap": True}, on_limit={"mode": "defer"}))
    issued = client_with_double.post("/api/keys", headers=admin, json={
        "team": "t", "service": "notify", "env": "prod"}).json()
    lg.call(issued["key"], "/a")
    assert lg.call(issued["key"], "/b").status_code == 202
    client_with_double.post(f"/api/keys/{issued['id']}/revoke", headers=admin)
    clock[0] += 86400
    with st.sessions() as s:
        s.scalars(select(DeferredRequest)).one().due_at = "2020-01-01T00:00:00+00:00"
        s.commit()
    assert client_with_double.post("/api/deferred/drain", headers=admin).json()["failed"] == 1
    assert len(echo_vendor.requests) == 1


# ---------- failover ----------

def _weather_adapter() -> FailoverAdapter:
    return FailoverAdapter(
        request=lambda path, query: ("/forecast", [("lat", dict(query).get("lat", "0"))]),
        response=lambda body: json.dumps({"normalized": True, "len": len(body)}).encode())


@pytest.mark.parametrize("threshold", [50, 95])
def test_failover_routes_to_the_backup_through_the_adapter(
        client_with_double: TestClient, lg: Any, admin: dict[str, str],
        echo_vendor: EchoVendor, threshold: int, monkeypatch: pytest.MonkeyPatch) -> None:
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    st.adapters.register("weather", "backup", _weather_adapter())
    lg.vendor("weather", "https://api.weather.example.com")
    lg.vendor("backup", "https://api.backup.example.com")
    lg.activate(policy_doc("backup", "https://api.backup.example.com",
                           billing={"meter": "requests", "daily_quota": 1000, "hard_cap": True}))
    rules = [{"when": f"quota_pct >= {threshold}", "action": "failover",
              "params": {"target_vendor": "backup"}}]
    lg.activate(policy_doc("weather", "https://api.weather.example.com", enforcement_rules=rules,
                           billing={"meter": "requests", "daily_quota": 100, "hard_cap": True}))
    key = lg.key()
    # Time through the final response body. Leave background audit writes enabled.
    app = client_with_double.app
    stack = app.middleware_stack
    routed: list[float] = []
    baseline: list[float] = []

    async def timed(scope: Scope, receive: Receive, send: Send) -> None:
        samples = baseline if scope["path"] == "/healthz" else routed
        start = time.perf_counter()

        async def measured_send(message: Message) -> None:
            await send(message)
            if message["type"] == "http.response.body" and not message.get("more_body"):
                samples.append((time.perf_counter() - start) * 1000)

        await stack(scope, receive, measured_send)

    results = []
    with monkeypatch.context() as patch:
        patch.setattr(app, "middleware_stack", timed)
        for i in range(150):
            results.append(lg.call(key, f"/current?lat={i}", vendor="weather"))
            assert client_with_double.get("/healthz").status_code == 200
    assert len(routed) == len(baseline) == 150
    added = statistics.median(routed) - statistics.median(baseline)
    backup_added = statistics.median(routed[threshold:]) - statistics.median(baseline[threshold:])
    print(f"failover {threshold}% added p50={added:.3f} ms, backup only={backup_added:.3f} ms")
    failures = [(i, r.status_code) for i, r in enumerate(results, 1) if r.status_code != 200]
    assert not failures
    hosts = [r.url.host for r in echo_vendor.requests]
    # With a quota of 100, the threshold is also the number of primary calls.
    diverted = len(results) - threshold
    assert hosts == ["api.weather.example.com"] * threshold + ["api.backup.example.com"] * diverted
    assert "x-lg-failover" not in results[threshold - 1].headers
    assert results[threshold].headers["x-lg-failover"] == "backup"
    moved = results[-1]
    assert moved.headers["x-lg-failover"] == "backup" and moved.json() == {
        "normalized": True, "len": moved.json()["len"]}
    primary = client_with_double.get("/api/meters/weather", headers=admin).json()
    backup = client_with_double.get("/api/meters/backup", headers=admin).json()
    assert primary["daily_used"] == threshold and backup["daily_used"] == diverted


def test_failover_without_an_adapter_is_refused_and_flagged(
        client_with_double: TestClient, lg: Any, echo_vendor: EchoVendor) -> None:
    lg.vendor("weather", "https://api.weather.example.com")
    lg.vendor("backup", "https://api.backup.example.com")
    lg.activate(policy_doc("backup", "https://api.backup.example.com"))
    rules = [{"when": "quota_pct >= 0", "action": "failover",
              "params": {"target_vendor": "backup"}}]
    lg.activate(policy_doc("weather", "https://api.weather.example.com", enforcement_rules=rules))
    key = lg.key()
    r = lg.call(key, "/current", vendor="weather")
    assert r.status_code == 200 and "x-lg-failover" not in r.headers
    assert echo_vendor.requests[-1].url.host == "api.weather.example.com"
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    with st.sessions() as s:
        rules_seen = [f.rule_id for f in s.scalars(select(ComplianceFinding))]
    assert "FAILOVER_UNAVAILABLE" in rules_seen


# ---------- tokens and model downgrade ----------

def test_token_meter_prices_usage_and_downgrades_the_model(
        client_with_double: TestClient, lg: Any, admin: dict[str, str],
        echo_vendor: EchoVendor) -> None:
    lg.vendor("llm", "https://api.llm.example.com")
    rules = [{"when": "spend_pct_of_budget >= 50", "action": "downgrade_model",
              "params": {"from": "big", "to": "small"}}]
    lg.activate(policy_doc(
        "llm", "https://api.llm.example.com",
        billing={"meter": "tokens", "monthly_budget_usd": 1.0, "hard_cap": False,
                 "price_per_1k_tokens": {"big": 1.0, "small": 0.1}},
        enforcement_rules=rules, on_limit={"mode": "alert_only"}))
    echo_vendor.body = json.dumps({"model": "big", "usage": {"total_tokens": 600}}).encode()
    key = lg.key()
    first = lg.call(key, "/chat", vendor="llm", method="POST", json={"model": "big", "x": 1})
    assert first.status_code == 200
    assert json.loads(echo_vendor.requests[-1].content)["model"] == "big"
    meters = client_with_double.get("/api/meters/llm", headers=admin).json()
    assert meters["tokens_used"] == 600 and meters["spend_usd"] == pytest.approx(0.6)
    lg.call(key, "/chat", vendor="llm", method="POST", json={"model": "big", "x": 2})
    assert json.loads(echo_vendor.requests[-1].content)["model"] == "small"  # 60% >= 50%


# ---------- policy requirements ----------

def test_vendor_without_a_policy_passes_through_unless_a_policy_is_required(
        settings: Settings, admin: dict[str, str], echo_vendor: EchoVendor) -> None:
    strict = settings.model_copy(update={"require_policy": True})
    with TestClient(create_app(strict, client_factory=double_factory(echo_vendor))) as client:
        client.post("/api/vendors", json={"slug": "geo", "base_url": BASE}, headers=admin)
        key = client.post("/api/keys", headers=admin, json={
            "team": "t", "service": "s", "env": "prod"}).json()["key"]
        r = client.get("/proxy/geo/x", headers={"x-lg-key": key})
        assert r.status_code == 403 and r.json()["error"]["code"] == "LG_NO_POLICY"
        assert echo_vendor.requests == []


def test_usage_events_record_the_decision_that_was_applied(
        client_with_double: TestClient, lg: Any) -> None:
    lg.vendor("geo")
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 1,
                                           "hard_cap": True}))
    key = lg.key()
    lg.call(key, "/a")
    lg.call(key, "/b")
    assert outcomes(client_with_double) == ["forwarded", "enforced:block:on_limit:block"]
