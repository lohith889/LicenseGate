"""The decision engine: one load sweep, several vendor archetypes, table-driven."""

from __future__ import annotations

from typing import Any

import pytest

from app.compiler.schema import LicensePolicy
from app.proxy.meters import MeterState
from app.proxy.policy_engine import Decision, RequestCtx, decide

NOW = 1_800_000_000.0
ENVS = ["dev", "staging", "prod"]


def policy(**changes: Any) -> LicensePolicy:
    data: dict[str, Any] = {
        "vendor": "v", "base_url": "https://api.example.com",
        "billing": {"meter": "requests", "daily_quota": 1000, "hard_cap": True},
        "legal_invariants": {"allowed_environments": ENVS, "max_cache_ttl_seconds": 600},
        "enforcement_rules": [
            {"when": "quota_pct >= 80", "action": "alert", "params": {}},
            {"when": "quota_pct >= 80", "action": "enable_cache", "params": {"ttl_seconds": 600}},
            {"when": "quota_pct >= 95", "action": "shed",
             "params": {"envs": ["dev"], "priorities": ["batch"]}},
        ],
        "on_limit": {"mode": "block"},
    }
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(data.get(key), dict):
            data[key] = {**data[key], **value}
        else:
            data[key] = value
    return LicensePolicy.model_validate(data)


def ctx(env: str = "prod", priority: str = "standard", path: str = "/v1/items") -> RequestCtx:
    return RequestCtx("v", env, priority, "team", "svc", "GET", path)


def state(daily_used: int = 0, **kw: Any) -> MeterState:
    return MeterState(now=NOW, daily_used=daily_used, seconds_to_day_reset=3600, **kw)


ARCHETYPES: dict[str, LicensePolicy] = {
    "optional_block": policy(),
    "critical_defer": policy(on_limit={"mode": "defer"}, ops={"criticality": "critical"}),
    "critical_overage_capped": policy(
        on_limit={"mode": "allow_overage", "overage_cap_pct": 20}, ops={"criticality": "critical"},
        billing={"meter": "requests", "daily_quota": 1000, "hard_cap": False}),
    "standard_degrade": policy(on_limit={"mode": "degrade"}),
    "alert_only": policy(on_limit={"mode": "alert_only"},
                         billing={"meter": "requests", "daily_quota": 1000}),
}

# (archetype, used out of 1000, expected action, expected reason fragment)
SWEEP = [
    ("optional_block", 500, "allow", "within_limits"),
    ("optional_block", 800, "allow", "within_limits"),
    ("optional_block", 950, "allow", "within_limits"),
    ("optional_block", 1000, "block", "quota_exhausted"),
    ("optional_block", 1100, "block", "quota_exhausted"),
    ("critical_defer", 950, "allow", "within_limits"),
    ("critical_defer", 1000, "defer", "deferred_until_reset"),
    ("critical_overage_capped", 1000, "allow", "overage_allowed"),
    ("critical_overage_capped", 1199, "allow", "overage_allowed"),
    ("critical_overage_capped", 1200, "block", "overage_cap_reached"),
    ("standard_degrade", 999, "allow", "within_limits"),
    ("standard_degrade", 1000, "shed", "degraded_at_limit"),
    ("alert_only", 1000, "allow", "alert_only"),
    ("alert_only", 5000, "allow", "alert_only"),
]


@pytest.mark.parametrize(("name", "used", "action", "reason"), SWEEP)
def test_same_load_sweep_gives_vendor_specific_outcomes(name: str, used: int, action: str,
                                                        reason: str) -> None:
    decision = decide(ctx(), state(used), ARCHETYPES[name])
    assert (decision.action, decision.reason) == (action, reason)


def test_same_load_different_vendors_behave_differently() -> None:
    at_limit = {name: decide(ctx(), state(1000), p).action for name, p in ARCHETYPES.items()}
    assert at_limit == {"optional_block": "block", "critical_defer": "defer",
                        "critical_overage_capped": "allow", "standard_degrade": "shed",
                        "alert_only": "allow"}


def test_critical_vendors_are_not_blocked_by_their_default_mode() -> None:
    from app.compiler.templates import default_on_limit

    for hard_cap in (True, False):
        assert default_on_limit("critical", hard_cap).mode != "block"


def test_cache_starts_at_80_percent_and_only_within_the_contract() -> None:
    p = policy()
    assert decide(ctx(), state(799), p).cache_ttl is None
    at80 = decide(ctx(), state(800), p)
    assert at80.cache_ttl == 600 and at80.alerts == ("rule#0",)
    short = policy(legal_invariants={"allowed_environments": ENVS, "max_cache_ttl_seconds": 60})
    assert decide(ctx(), state(800), short).cache_ttl == 60  # never longer than the contract


@pytest.mark.parametrize("ceiling", [0])
def test_forbidden_caching_is_never_offered(ceiling: int) -> None:
    p = policy(legal_invariants={"allowed_environments": ENVS, "max_cache_ttl_seconds": ceiling})
    for used in (0, 800, 950, 999):
        assert decide(ctx(), state(used), p).cache_ttl is None


def test_endpoint_override_can_forbid_caching_for_one_path() -> None:
    p = policy(legal_invariants={
        "allowed_environments": ENVS, "max_cache_ttl_seconds": 600,
        "endpoint_overrides": {"/v1/prices*": {"max_cache_ttl_seconds": 0}}})
    assert decide(ctx(path="/v1/items"), state(850), p).cache_ttl == 600
    assert decide(ctx(path="/v1/prices/today"), state(850), p).cache_ttl is None


def test_shedding_removes_dev_and_batch_but_not_critical_prod() -> None:
    p = policy()
    assert decide(ctx("dev", "standard"), state(950), p).action == "shed"
    assert decide(ctx("prod", "batch"), state(950), p).action == "shed"
    assert decide(ctx("prod", "standard"), state(950), p).action == "allow"
    assert decide(ctx("prod", "critical"), state(950), p).action == "allow"
    assert decide(ctx("dev", "critical"), state(950), p).action == "allow"


def test_environment_guard_refuses_before_any_meter() -> None:
    p = policy(legal_invariants={"allowed_environments": ["prod"], "max_cache_ttl_seconds": 0})
    decision = decide(ctx("dev"), state(0), p)
    assert (decision.action, decision.code, decision.status) == ("block", "LG_ENV_NOT_ALLOWED", 403)


def test_requests_per_minute_is_enforced_with_retry_after() -> None:
    p = policy(limits={"requests_per_minute": 60})
    ok = decide(ctx(), state(10, minute_used=59), p)
    over = decide(ctx(), state(10, minute_used=60, minute_retry_after=17), p)
    assert ok.action == "allow"
    assert (over.action, over.status, over.retry_after) == ("throttle", 429, 17)


def test_burst_ceiling_throttles_request_meters_but_not_burst_billed_meters() -> None:
    requests = policy(billing={"meter": "requests", "daily_quota": 1000, "burst_limit": 5,
                               "hard_cap": True})
    assert decide(ctx(), state(0, burst_used=5), requests).action == "throttle"
    billed = policy(billing={"meter": "burst", "burst_limit": 5, "hard_cap": False},
                    enforcement_rules=[], on_limit={"mode": "alert_only"})
    assert decide(ctx(), state(0, burst_used=4), billed).action == "allow"


def test_burst_billed_vendor_throttles_batch_first_then_standard() -> None:
    p = policy(
        billing={"meter": "burst", "burst_limit": 10, "hard_cap": False},
        enforcement_rules=[
            {"when": "burst_rate_pct >= 70", "action": "throttle",
             "params": {"envs": ["dev"], "priorities": ["batch"], "rate_per_second": 5}},
            {"when": "burst_rate_pct >= 90", "action": "throttle",
             "params": {"priorities": ["standard", "batch"], "rate_per_second": 1}},
        ], on_limit={"mode": "require_approval"})
    assert decide(ctx("prod", "batch"), state(0, burst_used=7), p).action == "throttle"
    assert decide(ctx("prod", "standard"), state(0, burst_used=7), p).action == "allow"
    assert decide(ctx("prod", "standard"), state(0, burst_used=9), p).action == "throttle"
    assert decide(ctx("prod", "critical"), state(0, burst_used=9), p).action == "allow"
    assert decide(ctx("prod", "critical"), state(0, burst_used=10), p).action == "require_approval"


def test_switching_block_to_allow_overage_changes_the_very_next_decision() -> None:
    blocked = policy()
    assert decide(ctx(), state(1000), blocked).action == "block"
    switched = policy(on_limit={"mode": "allow_overage", "overage_cap_pct": 50})
    assert decide(ctx(), state(1000), switched).action == "allow"


def test_time_boxed_override_lifts_a_block_until_it_expires() -> None:
    from datetime import UTC, datetime

    until = datetime.fromtimestamp(NOW + 600, UTC).isoformat()
    p = policy(on_limit={"mode": "block", "overage_cap_pct": 50,
                         "active_override": {"mode": "allow_overage", "until": until,
                                             "reason": "launch", "by": "ops"}})
    assert decide(ctx(), state(1000), p).action == "allow"
    expired = MeterState(now=NOW + 601, daily_used=1000, seconds_to_day_reset=3600)
    assert decide(ctx(), expired, p).action == "block"


def test_fallback_chain_continues_when_the_overage_cap_is_reached() -> None:
    p = policy(on_limit={"mode": "allow_overage", "overage_cap_pct": 10,
                         "then": [{"mode": "degrade"}]},
               billing={"meter": "requests", "daily_quota": 1000, "hard_cap": False})
    assert decide(ctx(), state(1050), p).action == "allow"
    capped = decide(ctx("prod", "standard"), state(1100), p)
    assert (capped.action, capped.reason) == ("shed", "degraded_at_limit")
    assert decide(ctx("prod", "critical"), state(1100), p).action == "allow"


def test_overage_cap_in_usd_uses_the_per_thousand_price() -> None:
    p = policy(on_limit={"mode": "allow_overage", "overage_cap_usd": 1.0},
               billing={"meter": "requests", "daily_quota": 1000, "hard_cap": False,
                        "overage_per_1k_usd": 2.0})
    assert decide(ctx(), state(1400), p).action == "allow"   # 401 over = $0.80
    assert decide(ctx(), state(1500), p).action == "block"   # 501 over = $1.00+


def test_internal_allowance_below_the_real_quota_drives_the_thresholds() -> None:
    p = policy(billing={"meter": "requests", "daily_quota": 3000, "hard_cap": True,
                        "internal_allowance": {"daily": 100}})
    assert decide(ctx(), state(79), p).cache_ttl is None
    assert decide(ctx(), state(80), p).cache_ttl == 600
    assert decide(ctx(), state(100), p).action == "block"


def test_failover_rule_routes_to_the_named_vendor_before_the_limit_is_hit() -> None:
    p = policy(enforcement_rules=[{"when": "quota_pct >= 95", "action": "failover",
                                   "params": {"target_vendor": "open-meteo"}}])
    assert decide(ctx(), state(940), p).action == "allow"
    moved = decide(ctx(), state(950), p)
    assert (moved.action, moved.params["to"]) == ("failover", "open-meteo")
    assert decide(ctx(), state(1000), p).action == "failover"  # failover beats refusing at 100%


def test_downgrade_model_triggers_on_spend_and_names_both_models() -> None:
    p = policy(
        billing={"meter": "tokens", "monthly_budget_usd": 100.0,
                 "price_per_1k_tokens": {"big": 0.01, "small": 0.001}},
        enforcement_rules=[{"when": "spend_pct_of_budget >= 85", "action": "downgrade_model",
                            "params": {"from": "big", "to": "small"}}],
        on_limit={"mode": "block"})
    assert decide(ctx(), state(0, spend_usd=84.0), p).action == "allow"
    decision = decide(ctx(), state(0, spend_usd=85.0), p)
    assert (decision.action, decision.params["to"]) == ("downgrade_model", "small")
    assert decide(ctx(), state(0, spend_usd=100.0), p).action == "block"


def test_decisions_are_deterministic_and_carry_the_rule_that_fired() -> None:
    p, s = policy(), state(950)
    first, second = decide(ctx("dev"), s, p), decide(ctx("dev"), s, p)
    assert first == second
    assert first.rule == "rule#2" and first.label == "shed:rule#2"


def test_decision_type_flags_refusals() -> None:
    assert Decision("block", "x").refuses and not Decision("allow", "x").refuses
