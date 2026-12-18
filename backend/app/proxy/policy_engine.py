"""``decide(ctx, state, policy)``: the pure, deterministic decision (PLAN.md 3.3).

No I/O, no clock, no model call. The same inputs always give the same ``Decision``, and the code
is identical for every vendor: only the approved policy changes the outcome.

Order of evaluation:
 1. Guards that always apply: allowed environment, requests-per-minute ceiling, burst ceiling.
 2. Rules whose trigger is true and whose scope matches this request. The most restrictive refusal
    wins: block > shed > throttle > defer > require_approval. Then failover.
 3. At 100% of the meter, ``on_limit`` decides (time-boxed override first, then the fallback chain).
 4. Otherwise: downgrade_model, then an allowed request with the cache ttl and alerts that fired.
"""

from __future__ import annotations

import fnmatch
import operator
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from app.analytics.forecaster import forecast
from app.compiler.schema import LicensePolicy, Rule
from app.proxy.meters import MeterState

REFUSALS = ("block", "shed", "throttle", "defer", "require_approval")
_OPS = {">=": operator.ge, "<=": operator.le, "==": operator.eq, ">": operator.gt,
        "<": operator.lt}


@dataclass(frozen=True)
class RequestCtx:
    vendor: str
    env: str
    priority: str
    team: str
    service: str
    method: str
    path: str


@dataclass(frozen=True)
class Decision:
    """``action`` is what to do with the request; ``cache_ttl`` and ``alerts`` ride along."""

    # allow, block, shed, throttle, defer, require_approval, failover or downgrade_model
    action: str
    reason: str
    rule: str | None = None
    status: int = 200
    code: str | None = None
    retry_after: int | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    cache_ttl: int | None = None
    alerts: tuple[str, ...] = ()
    overage: bool = False
    metrics: Mapping[str, float | None] = field(default_factory=dict)

    @property
    def refuses(self) -> bool:
        return self.action in REFUSALS

    @property
    def label(self) -> str:
        """Short text for usage events: the action and the rule or reason behind it."""
        return f"{self.action}:{self.rule or self.reason}"


def effective_quota(policy: LicensePolicy) -> tuple[int | None, str | None]:
    """The quota the meter is measured against: the real quota or a lower internal allowance."""
    b = policy.billing
    allowance = b.internal_allowance or {}
    for window, real in (("day", b.daily_quota), ("month", b.monthly_quota)):
        key = "daily" if window == "day" else "monthly"
        values = [v for v in (real, allowance.get(key)) if v is not None]
        if values:
            return int(min(values)), window
    return None, None


def compute_metrics(policy: LicensePolicy, state: MeterState) -> dict[str, float | None]:
    b = policy.billing
    quota, window = effective_quota(policy)
    used = state.daily_used if window == "day" else state.monthly_used
    return {
        "quota_pct": 100.0 * used / quota if quota else None,
        "burst_rate_pct": 100.0 * state.burst_used / b.burst_limit if b.burst_limit else None,
        "spend_usd": state.spend_usd if b.meter in ("spend_usd", "tokens") else None,
        "spend_pct_of_budget": (100.0 * state.spend_usd / b.monthly_budget_usd
                                if b.monthly_budget_usd else None),
        "forecast_days_to_limit": (forecast(state, quota, window).days_to_limit
                                   if b.meter == "requests" else None),
        "upstream_429_rate": state.upstream_429_rate,
    }


def _scope_matches(rule: Rule, ctx: RequestCtx) -> bool:
    envs, priorities = rule.params.get("envs"), rule.params.get("priorities")
    services = rule.params.get("services") if rule.action == "shed" else None
    if envs is None and priorities is None and services is None:
        matched = True
    else:
        matched = (ctx.env in (envs or ()) or ctx.priority in (priorities or ())
                   or ctx.service in (services or ()))
    if rule.action in ("shed", "throttle") and ctx.priority == "critical":
        return False  # critical traffic is shed last, never by a threshold rule
    return matched


def _fired(policy: LicensePolicy, metrics: Mapping[str, float | None], ctx: RequestCtx
           ) -> list[tuple[int, Rule]]:
    out: list[tuple[int, Rule]] = []
    for index, rule in enumerate(policy.enforcement_rules):
        metric, op, threshold = rule.parsed()
        value = metrics.get(metric)
        if value is not None and _OPS[op](value, threshold) and _scope_matches(rule, ctx):
            out.append((index, rule))
    return out


def _cache_ttl(policy: LicensePolicy, ctx: RequestCtx, requested: int | None) -> int | None:
    """Caching is only ever as long as the contract allows; zero means forbidden."""
    inv = policy.legal_invariants
    ceiling = inv.max_cache_ttl_seconds
    for pattern, override in inv.endpoint_overrides.items():
        if fnmatch.fnmatch("/" + ctx.path.lstrip("/"), pattern):
            ceiling = min(ceiling, override.max_cache_ttl_seconds)
    ttl = ceiling if requested is None else min(requested, ceiling)
    return ttl if ttl > 0 else None


def _override_mode(policy: LicensePolicy, now: float) -> tuple[str, dict[str, Any]] | None:
    ov = policy.on_limit.active_override
    if not ov or "mode" not in ov or "until" not in ov:
        return None
    try:
        until = datetime.fromisoformat(str(ov["until"])).timestamp()
    except ValueError:
        return None
    if now >= until:
        return None
    return str(ov["mode"]), dict(ov.get("params") or {})


def _exhausted(policy: LicensePolicy, metrics: Mapping[str, float | None]) -> bool:
    quota_pct = metrics.get("quota_pct")
    if quota_pct is not None and quota_pct >= 100:
        return True
    if policy.billing.meter in ("spend_usd", "tokens"):
        spend_pct = metrics.get("spend_pct_of_budget")
        return spend_pct is not None and spend_pct >= 100
    if policy.billing.meter == "burst":
        burst_pct = metrics.get("burst_rate_pct")
        return burst_pct is not None and burst_pct >= 100
    return False


def _overage_exceeds_cap(policy: LicensePolicy, state: MeterState) -> tuple[bool, bool]:
    """(cap reached, cap measurable). The request being decided counts as one more unit."""
    ol, b = policy.on_limit, policy.billing
    if ol.overage_cap_pct is None and ol.overage_cap_usd is None:
        return False, True
    quota, window = effective_quota(policy)
    if b.meter in ("spend_usd", "tokens") and b.monthly_budget_usd:
        over_amount, base, unit_cost = state.spend_usd - b.monthly_budget_usd, \
            b.monthly_budget_usd, 1.0
    elif quota:
        used = state.daily_used if window == "day" else state.monthly_used
        over_amount, base = used + 1 - quota, float(quota)
        unit_cost = (b.overage_per_1k_usd or 0.0) / 1000 if b.overage_per_1k_usd else 0.0
    else:
        return False, False
    reached, measurable = False, True
    if ol.overage_cap_pct is not None:
        reached = reached or over_amount / base * 100 > ol.overage_cap_pct
    if ol.overage_cap_usd is not None:
        if unit_cost > 0:
            reached = reached or over_amount * unit_cost > ol.overage_cap_usd
        else:
            measurable = ol.overage_cap_pct is not None
    return reached, measurable


def _from_mode(mode: str, params: Mapping[str, Any], ctx: RequestCtx, policy: LicensePolicy,
               state: MeterState, metrics: Mapping[str, float | None], alerts: list[str]
               ) -> Decision | None:
    """Turn one on_limit mode into a decision. ``None`` means 'this step cannot decide; try the
    next one in the chain' (used when an overage cap has been reached)."""
    _, window = effective_quota(policy)
    reset = state.seconds_to_day_reset if window == "day" else state.seconds_to_month_reset

    def make(action: str, reason: str, status: int = 200, code: str | None = None,
             overage: bool = False) -> Decision:
        return Decision(action, reason, rule=f"on_limit:{mode}", status=status, code=code,
                        retry_after=reset, alerts=tuple(alerts), overage=overage, metrics=metrics)

    if mode == "block":
        return make("block", "quota_exhausted", int(params.get("status_code", 403)),
                    str(params.get("code", "LICENSE_QUOTA_EXCEEDED")))
    if mode == "allow_overage":
        reached, measurable = _overage_exceeds_cap(policy, state)
        if reached:
            return None
        if not measurable:
            alerts.append("overage_cap_unmeasurable")
        return make("allow", "overage_allowed", overage=True)
    if mode == "degrade":
        shed = tuple(params.get("shed_priorities", ("batch", "standard")))
        if ctx.priority in shed or ctx.env == "dev":
            return make("shed", "degraded_at_limit", 503, "LICENSE_DEGRADED")
        return make("allow", "critical_kept_at_limit", overage=True)
    if mode == "require_approval":
        return make("require_approval", "approval_required", 403, "LG_APPROVAL_REQUIRED")
    if mode == "defer":
        return make("defer", "deferred_until_reset", 202, "LG_DEFERRED")
    if mode == "alert_only":
        alerts.append("limit_reached_alert_only")
        return make("allow", "alert_only", overage=True)
    return make("block", "unknown_on_limit_mode", 403, "LG_POLICY_INVALID")


def _at_limit(ctx: RequestCtx, state: MeterState, policy: LicensePolicy,
              metrics: Mapping[str, float | None], alerts: list[str]) -> Decision:
    override = _override_mode(policy, state.now)
    chain: list[tuple[str, Mapping[str, Any]]] = []
    if override is not None:
        chain.append(override)
    chain.append((policy.on_limit.mode, policy.on_limit.params))
    chain.extend((str(step.get("mode", "block")), dict(step.get("params") or {}))
                 for step in policy.on_limit.then)
    for mode, params in chain:
        decided = _from_mode(mode, params, ctx, policy, state, metrics, alerts)
        if decided is not None:
            return decided
    _, window = effective_quota(policy)
    reset = state.seconds_to_day_reset if window == "day" else state.seconds_to_month_reset
    return Decision("block", "overage_cap_reached", rule="on_limit:cap", status=403,
                    code="LICENSE_OVERAGE_CAP_REACHED", retry_after=reset,
                    alerts=tuple(alerts), metrics=metrics)


def decide(ctx: RequestCtx, state: MeterState, policy: LicensePolicy) -> Decision:
    inv = policy.legal_invariants
    metrics = compute_metrics(policy, state)

    if ctx.env not in inv.allowed_environments:
        return Decision("block", "environment_not_allowed", rule="guard:environment", status=403,
                        code="LG_ENV_NOT_ALLOWED", metrics=metrics)
    rpm = policy.limits.requests_per_minute
    if rpm is not None and state.minute_used >= rpm:
        return Decision("throttle", "requests_per_minute_ceiling", rule="guard:rpm", status=429,
                        code="LG_RATE_LIMITED", retry_after=state.minute_retry_after,
                        metrics=metrics)
    b = policy.billing
    if b.meter != "burst" and b.burst_limit is not None and state.burst_used >= b.burst_limit:
        return Decision("throttle", "burst_ceiling", rule="guard:burst", status=429,
                        code="LG_RATE_LIMITED", retry_after=state.burst_retry_after,
                        metrics=metrics)

    fired = _fired(policy, metrics, ctx)
    alerts = [f"rule#{i}" for i, r in fired if r.action == "alert"]
    cache_request: int | None = None
    cache_wanted = False
    for _, rule in fired:
        if rule.action == "enable_cache":
            cache_wanted = True
            ttl = rule.params.get("ttl_seconds")
            cache_request = int(ttl) if ttl is not None else cache_request
    ttl = _cache_ttl(policy, ctx, cache_request) if cache_wanted else None

    for action in REFUSALS:
        for index, rule in fired:
            if rule.action != action:
                continue
            window_reset = state.seconds_to_day_reset
            if action == "throttle":
                per_second = float(rule.params.get("rate_per_second", 1))
                window = b.burst_window_seconds or 1
                if state.burst_used < per_second * window:
                    continue  # still under the throttled rate: let it through
                return Decision("throttle", "throttled", rule=f"rule#{index}", status=429,
                                code="LG_RATE_LIMITED", retry_after=state.burst_retry_after,
                                alerts=tuple(alerts), metrics=metrics)
            status = {"block": 403, "shed": 503, "defer": 202, "require_approval": 403}[action]
            code = {"block": str(rule.params.get("code", "LICENSE_BLOCKED")),
                    "shed": "LICENSE_SHED", "defer": "LG_DEFERRED",
                    "require_approval": "LG_APPROVAL_REQUIRED"}[action]
            return Decision(action, action, rule=f"rule#{index}", status=status, code=code,
                            retry_after=window_reset, alerts=tuple(alerts), metrics=metrics)

    for index, rule in fired:
        if rule.action == "failover" and rule.params.get("target_vendor"):
            return Decision("failover", "failover", rule=f"rule#{index}",
                            params={"to": str(rule.params["target_vendor"])}, cache_ttl=ttl,
                            alerts=tuple(alerts), metrics=metrics)

    if _exhausted(policy, metrics):
        decided = _at_limit(ctx, state, policy, metrics, alerts)
        if decided.action == "allow":
            return Decision("allow", decided.reason, rule=decided.rule, overage=decided.overage,
                            cache_ttl=ttl, alerts=decided.alerts, metrics=metrics)
        return decided

    for index, rule in fired:
        if rule.action == "downgrade_model" and rule.params.get("to"):
            return Decision("downgrade_model", "downgrade_model", rule=f"rule#{index}",
                            params={"from": rule.params.get("from"), "to": rule.params["to"]},
                            cache_ttl=ttl, alerts=tuple(alerts), metrics=metrics)

    return Decision("allow", "within_limits", cache_ttl=ttl, alerts=tuple(alerts),
                    metrics=metrics)
