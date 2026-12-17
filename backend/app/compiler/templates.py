"""Archetype classification and starter rule lists. The admin edits these in Policy Review."""

from __future__ import annotations

from typing import Any, Literal

from app.compiler.schema import Billing, Invariants, OnLimit, Rule

Archetype = Literal["hard_quota", "burst_billed", "pay_as_you_go", "flat_fee_seats"]


def classify(billing: Billing) -> Archetype:
    if billing.meter == "seats":
        return "flat_fee_seats"
    if billing.meter == "burst":
        return "burst_billed"
    if billing.meter in ("spend_usd", "tokens"):
        return "pay_as_you_go"
    return "hard_quota"


def default_on_limit(criticality: str, hard_cap: bool) -> OnLimit:
    """Safe defaults from PLAN.md 3.6. A hard-capped vendor refuses calls, so overage is moot."""
    if criticality == "critical":
        if hard_cap:
            return OnLimit(mode="defer", params={"retry_after": "window_reset"})
        return OnLimit(mode="allow_overage", overage_cap_pct=20.0)
    if criticality == "optional" and hard_cap:
        return OnLimit(mode="block", params={"status_code": 403, "code": "LICENSE_QUOTA_EXCEEDED"})
    if hard_cap and criticality == "standard":
        return OnLimit(mode="degrade", params={"shed_priorities": ["batch"]})
    return OnLimit(mode="require_approval")


def starter_rules(archetype: Archetype, billing: Billing, inv: Invariants) -> list[Rule]:
    rules: list[Rule] = []

    def add(when: str, action: str, **params: Any) -> None:
        rules.append(Rule(when=when, action=action, params=params))  # type: ignore[arg-type]

    if archetype == "hard_quota":
        if billing.daily_quota is None and billing.monthly_quota is None:
            return rules  # no quota to measure against; the validator warns (LG-W204)
        add("quota_pct >= 80", "alert", channels=["email:platform"])
        if inv.max_cache_ttl_seconds > 0:
            add("quota_pct >= 80", "enable_cache", ttl_seconds=inv.max_cache_ttl_seconds)
        add("quota_pct >= 95", "shed", envs=["dev"], priorities=["batch"])
    elif archetype == "burst_billed":
        if billing.burst_limit is None:
            return rules
        add("burst_rate_pct >= 70", "throttle", envs=["staging", "dev"], priorities=["batch"],
            rate_per_second=5)
        add("burst_rate_pct >= 90", "throttle", priorities=["standard", "batch"], rate_per_second=1)
        if billing.monthly_budget_usd:
            add("spend_pct_of_budget >= 90", "alert", channels=["slack:finops"])
    elif archetype == "pay_as_you_go":
        if billing.monthly_budget_usd:
            add("spend_pct_of_budget >= 50", "alert", channels=["slack:finops"])
            add("spend_pct_of_budget >= 80", "alert", channels=["slack:finops", "email:eng-leads"])
        models = sorted(billing.price_per_1k_tokens, key=billing.price_per_1k_tokens.get,  # type: ignore[arg-type]
                        reverse=True)
        if len(models) >= 2 and billing.monthly_budget_usd:
            add("spend_pct_of_budget >= 85", "downgrade_model", **{"from": models[0],
                                                                   "to": models[-1]})
    else:  # flat_fee_seats
        add("forecast_days_to_limit <= 30", "alert", channels=["email:procurement"])
    return rules
