"""Meaning checks for a parsed policy. Every code is listed in PLAN.md 4.2.

Errors block approval and activation. Warnings must be acknowledged by the reviewer but do not
block. ``validate_policy`` is a pure function: same policy in, same issues out.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import urlsplit

from pydantic import ValidationError

from app.compiler.schema import LicensePolicy, Rule

ALLOWED_CERT_ERROR = ("fail_closed", "alert_and_fail_over")


@dataclass(frozen=True)
class Issue:
    code: str
    severity: str  # "error" | "warning"
    message: str
    path: str = ""

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


def _err(code: str, message: str, path: str = "") -> Issue:
    return Issue(code, "error", message, path)


def _warn(code: str, message: str, path: str = "") -> Issue:
    return Issue(code, "warning", message, path)


def has_errors(issues: list[Issue]) -> bool:
    return any(i.severity == "error" for i in issues)


def parse_policy(data: Mapping[str, Any]) -> tuple[LicensePolicy | None, list[Issue]]:
    """Schema-level parse. Pydantic errors become ``LG-E100`` issues (inputs are not echoed)."""
    try:
        return LicensePolicy.model_validate(data), []
    except ValidationError as exc:
        issues = [
            _err("LG-E100", e["msg"], ".".join(str(p) for p in e["loc"]))
            for e in exc.errors(include_input=False, include_url=False)
        ]
        return None, issues


def _is_https(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and bool(parts.hostname)


def _check_params(i: int, rule: Rule) -> list[Issue]:
    p, path, a = rule.params, f"enforcement_rules[{i}].params", rule.action
    out: list[Issue] = []

    def need(cond: bool, message: str) -> None:
        if not cond:
            out.append(_err("LG-E110", f"{a}: {message}", path))

    if a == "enable_cache":
        need(isinstance(p.get("ttl_seconds"), int) and p["ttl_seconds"] >= 1,
             "ttl_seconds must be a positive integer")
    elif a == "failover":
        need(isinstance(p.get("target_vendor"), str) and bool(p["target_vendor"]),
             "target_vendor is required")
    elif a == "downgrade_model":
        need(isinstance(p.get("from"), str) and isinstance(p.get("to"), str),
             "'from' and 'to' model names are required")
    elif a == "throttle":
        rate = p.get("rate_per_second")
        need(isinstance(rate, (int, float)) and rate > 0, "rate_per_second must be positive")
    elif a == "shed":
        services = p.get("services")
        if "services" in p:
            need(isinstance(services, list) and bool(services)
                 and all(isinstance(s, str) and s.strip() == s and s for s in services),
                 "services must be a nonempty list of service names")
        need(bool(p.get("envs") or p.get("priorities") or services),
             "envs, priorities or services must name what to shed")
    return out


def _metric_has_meter(metric: str, policy: LicensePolicy) -> bool:
    b = policy.billing
    if metric == "quota_pct":
        return b.daily_quota is not None or b.monthly_quota is not None
    if metric == "burst_rate_pct":
        return b.burst_limit is not None
    if metric == "spend_pct_of_budget":
        return b.monthly_budget_usd is not None
    if metric == "spend_usd":
        return b.meter in ("spend_usd", "tokens") or b.monthly_budget_usd is not None
    return True  # forecast and 429-rate metrics are computed from telemetry


def _failover_issues(i: int, policy: LicensePolicy, rule: Rule,
                     others: Mapping[str, LicensePolicy] | None) -> list[Issue]:
    target_name = rule.params.get("target_vendor")
    if not isinstance(target_name, str) or not target_name:
        return []  # reported as LG-E110
    path = f"enforcement_rules[{i}].params.target_vendor"
    target = (others or {}).get(target_name)
    if target is None:
        return [_err("LG-E102", f"failover target '{target_name}' is not an active policy; "
                     "its terms cannot be compared", path)]
    out: list[Issue] = []
    if not _is_https(target.base_url):
        out.append(_err("LG-E105", f"failover target '{target_name}' is not https://", path))
    mine, theirs = policy.legal_invariants, target.legal_invariants
    if theirs.max_cache_ttl_seconds > mine.max_cache_ttl_seconds:
        out.append(_err("LG-E102", f"failover target allows longer caching "
                        f"({theirs.max_cache_ttl_seconds}s > {mine.max_cache_ttl_seconds}s)", path))
    if theirs.allow_ai_forwarding and not mine.allow_ai_forwarding:
        out.append(_err("LG-E102", "failover target allows AI forwarding but this vendor does not",
                        path))
    if theirs.pii_allowed and not mine.pii_allowed:
        out.append(_err("LG-E102", "failover target allows PII but this vendor does not", path))
    if not theirs.transport.require_https:
        out.append(_err("LG-E102", "failover target does not require HTTPS", path))
    return out


def validate_policy(policy: LicensePolicy,
                    others: Mapping[str, LicensePolicy] | None = None) -> list[Issue]:
    issues: list[Issue] = []
    inv = policy.legal_invariants

    # --- transport (LG-E105 / LG-E106) ---
    if not _is_https(policy.base_url):
        issues.append(_err("LG-E105", "vendor base_url must use https://", "base_url"))
    if not inv.transport.require_https:
        issues.append(_err("LG-E106", "transport.require_https cannot be disabled",
                           "legal_invariants.transport.require_https"))
    if inv.transport.min_tls not in ("1.2", "1.3"):
        issues.append(_err("LG-E106", "transport.min_tls must be 1.2 or 1.3",
                           "legal_invariants.transport.min_tls"))
    if policy.ops.on_cert_error not in ALLOWED_CERT_ERROR:
        issues.append(_err("LG-E106", f"ops.on_cert_error must be one of {ALLOWED_CERT_ERROR}",
                           "ops.on_cert_error"))

    if not inv.allowed_environments:
        issues.append(_err("LG-E112", "allowed_environments must not be empty",
                           "legal_invariants.allowed_environments"))

    # --- endpoint overrides must be stricter than the vendor-wide ceiling (LG-E101) ---
    for ep, override in inv.endpoint_overrides.items():
        if override.max_cache_ttl_seconds > inv.max_cache_ttl_seconds:
            issues.append(_err("LG-E101", f"override for {ep} allows longer caching than the "
                               "vendor ceiling", f"legal_invariants.endpoint_overrides.{ep}"))

    # --- rules ---
    seen: dict[tuple[str, str, str], float] = {}
    for i, rule in enumerate(policy.enforcement_rules):
        path = f"enforcement_rules[{i}]"
        issues.extend(_check_params(i, rule))
        metric, op, threshold = rule.parsed()

        if not _metric_has_meter(metric, policy):
            issues.append(_err("LG-E111", f"trigger '{metric}' has no matching limit in billing",
                               f"{path}.when"))

        if rule.action == "enable_cache":
            ttl = rule.params.get("ttl_seconds")
            if inv.max_cache_ttl_seconds == 0:
                issues.append(_err("LG-E101", "caching is forbidden by the contract "
                                   "(max_cache_ttl_seconds = 0)", path))
            elif isinstance(ttl, int) and ttl > inv.max_cache_ttl_seconds:
                issues.append(_err("LG-E101", f"ttl_seconds {ttl} exceeds the contract maximum "
                                   f"{inv.max_cache_ttl_seconds}", f"{path}.params.ttl_seconds"))
        elif rule.action == "block" and not policy.billing.hard_cap:
            issues.append(_err("LG-E103", "block requires billing.hard_cap = true", path))
        elif rule.action == "failover":
            issues.extend(_failover_issues(i, policy, rule, others))
        elif rule.action == "downgrade_model":
            models = policy.billing.price_per_1k_tokens
            for side in ("from", "to"):
                name = rule.params.get(side)
                if isinstance(name, str) and name not in models:
                    issues.append(_err(
                        "LG-E104", f"model '{name}' is not in billing.price_per_1k_tokens "
                        "(same contract)", f"{path}.params.{side}"))

        # An identical action/params at a higher threshold of the same metric adds nothing.
        key = (metric, rule.action, repr(sorted(rule.params.items(), key=lambda kv: kv[0])))
        if op in (">=", ">") and key in seen and threshold >= seen[key]:
            issues.append(_warn("LG-W201", f"rule is redundant: same action already triggers at "
                                f"{seen[key]:g}", path))
        elif op in (">=", ">"):
            seen[key] = threshold

    b = policy.billing
    if b.meter == "requests" and b.daily_quota is None and b.monthly_quota is None:
        issues.append(_warn("LG-W204", "meter is 'requests' but no daily or monthly quota is set; "
                            "usage thresholds cannot trigger", "billing"))

    # --- behavior at the limit (LG-E107 / LG-W203) ---
    chain = [policy.on_limit.mode, *[str(t.get("mode")) for t in policy.on_limit.then]]
    if "block" in chain:
        if not policy.billing.hard_cap and not policy.on_limit.acknowledge_block_without_cap:
            issues.append(_err("LG-E107", "on_limit block without a contractual hard cap needs "
                               "explicit operator acknowledgement", "on_limit.mode"))
        if policy.ops.criticality == "critical":
            issues.append(_warn("LG-W203", "block is selected for a critical vendor; blocking can "
                                "cost more in lost traffic than the overage fee", "on_limit.mode"))
    if policy.on_limit.mode == "allow_overage" and not (
            policy.on_limit.overage_cap_usd or policy.on_limit.overage_cap_pct):
        issues.append(_err("LG-E113", "allow_overage requires overage_cap_usd or overage_cap_pct",
                           "on_limit"))
    return issues
