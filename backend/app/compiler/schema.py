"""The ``license.yaml`` schema (PLAN.md 4.1).

The schema checks *shape*. Meaning (does a rule contradict the contract?) is checked by
``validator.py``, so a policy that parses can still be rejected with a coded error.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

ENVS = ("dev", "staging", "prod")
PRIORITIES = ("critical", "standard", "batch")
ACTIONS = (
    "alert", "enable_cache", "throttle", "shed", "failover", "downgrade_model",
    "block", "require_approval", "allow_overage", "defer",
)
LIMIT_MODES = ("block", "allow_overage", "degrade", "require_approval", "alert_only", "defer")
METERS = ("requests", "burst", "spend_usd", "tokens", "seats")
METRICS = (
    "quota_pct", "burst_rate_pct", "spend_usd", "spend_pct_of_budget",
    "forecast_days_to_limit", "upstream_429_rate",
)
GUARD_NAMES = ("pii_filter",)

_WHEN_RE = re.compile(
    r"^\s*(?P<metric>[a-z_0-9]+)\s*(?P<op>>=|<=|==|>|<)\s*(?P<value>-?\d+(?:\.\d+)?)\s*$"
)


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Transport(Strict):
    require_https: bool = True
    min_tls: str = "1.2"
    pin_sha256: list[str] = Field(default_factory=list)
    ca_bundle: str | None = None


class EndpointOverride(Strict):
    max_cache_ttl_seconds: int = Field(ge=0)


class Invariants(Strict):
    transport: Transport = Field(default_factory=Transport)
    allowed_environments: list[Literal["dev", "staging", "prod"]] = Field(default=["prod"])
    # 0 means caching is forbidden; this is the safe default when the contract is silent.
    max_cache_ttl_seconds: int = Field(default=0, ge=0)
    allow_ai_forwarding: bool = False
    pii_allowed: bool = False
    allow_training_on_inputs: bool = False
    redistribution: bool = False
    require_attribution_header: bool = False
    endpoint_overrides: dict[str, EndpointOverride] = Field(default_factory=dict)


class Billing(Strict):
    meter: Literal["requests", "burst", "spend_usd", "tokens", "seats"]
    hard_cap: bool = False
    daily_quota: int | None = Field(default=None, ge=1)
    monthly_quota: int | None = Field(default=None, ge=1)
    burst_limit: int | None = Field(default=None, ge=1)
    burst_window_seconds: int | None = Field(default=None, ge=1)
    monthly_budget_usd: float | None = Field(default=None, gt=0)
    base_cost_usd: float | None = Field(default=None, ge=0)
    overage_per_1k_usd: float | None = Field(default=None, ge=0)
    cost_per_burst_usd: float | None = Field(default=None, ge=0)
    pricing: str | None = None
    price_per_1k_tokens: dict[str, float] = Field(default_factory=dict)
    internal_allowance: dict[str, float] | None = None

    @property
    def quota_window(self) -> Literal["day", "month"] | None:
        if self.daily_quota is not None:
            return "day"
        if self.monthly_quota is not None:
            return "month"
        return None


class Limits(Strict):
    requests_per_minute: int | None = Field(default=None, ge=1)


class Rule(Strict):
    when: str
    action: Literal[
        "alert", "enable_cache", "throttle", "shed", "failover", "downgrade_model",
        "block", "require_approval", "allow_overage", "defer",
    ]
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("when")
    @classmethod
    def _when(cls, v: str) -> str:
        m = _WHEN_RE.match(v)
        if not m:
            raise ValueError("when must look like 'quota_pct >= 80'")
        if m["metric"] not in METRICS:
            raise ValueError(f"unknown metric '{m['metric']}'; expected one of {METRICS}")
        return v

    def parsed(self) -> tuple[str, str, float]:
        m = _WHEN_RE.match(self.when)
        assert m is not None  # checked by the field validator
        return m["metric"], m["op"], float(m["value"])


class Ops(Strict):
    criticality: Literal["critical", "standard", "optional"] = "standard"
    on_proxy_error: Literal["fail_open", "fail_closed"] = "fail_closed"
    on_cert_error: str = "fail_closed"


class OnLimit(Strict):
    mode: Literal["block", "allow_overage", "degrade", "require_approval", "alert_only", "defer"]
    params: dict[str, Any] = Field(default_factory=dict)
    overage_cap_usd: float | None = Field(default=None, gt=0)
    overage_cap_pct: float | None = Field(default=None, gt=0)
    then: list[dict[str, Any]] = Field(default_factory=list)
    # Permission for emergency overrides: allowed, max_duration_minutes, requires_reason.
    override: dict[str, Any] | None = None
    # The override in force right now: mode, until (ISO time), reason, by. Set by an operator.
    active_override: dict[str, Any] | None = None
    acknowledge_block_without_cap: bool = False


class LicensePolicy(Strict):
    vendor: str
    catalog_sha256: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    license_id: str | None = None
    tier: str | None = None
    renewal_date: date | None = None
    base_url: str
    billing: Billing
    limits: Limits = Field(default_factory=Limits)
    legal_invariants: Invariants = Field(default_factory=Invariants)
    guards: list[dict[str, Any]] = Field(default_factory=list)
    enforcement_rules: list[Rule] = Field(default_factory=list)
    ops: Ops = Field(default_factory=Ops)
    on_limit: OnLimit

    @field_validator("guards")
    @classmethod
    def _guards(cls, v: list[dict[str, Any]]) -> list[dict[str, Any]]:
        for g in v:
            if len(g) != 1 or next(iter(g)) not in GUARD_NAMES:
                raise ValueError(f"each guard must be exactly one of {GUARD_NAMES}")
        return v

    @model_validator(mode="after")
    def _transport_pins(self) -> LicensePolicy:
        for pin in self.legal_invariants.transport.pin_sha256:
            if not re.fullmatch(r"[0-9a-fA-F]{64}", pin):
                raise ValueError("pin_sha256 entries must be 64 hex characters")
        return self
