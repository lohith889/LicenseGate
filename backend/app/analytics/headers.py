"""Read only numeric quota counters. Never retain vendor header text."""
from typing import Any

from pydantic import BaseModel

from app.compiler.schema import LicensePolicy
from app.proxy.meters import MeterStore


class Counters(BaseModel):
    limit: int
    remaining: int
    reset: int
    observed_at: float
    proxy_used: int
    vendor_delta: int | None = None
    proxy_delta: int | None = None


def counters(headers: dict[str, str], now: float, proxy: int) -> Counters | None:
    for prefix in ("x-ratelimit-", "ratelimit-", "rate-limit-", "x-rate-limit-"):
        raw = [headers.get(prefix + field, "") for field in ("limit", "remaining", "reset")]
        if not all(0 < len(v) <= 15 and v.isascii() and v.isdecimal() for v in raw):
            continue
        limit, remaining, reset = map(int, raw)
        if limit and remaining <= limit and now < reset <= now + 32 * 86400:
            return Counters(limit=limit, remaining=remaining, reset=reset,
                            observed_at=now, proxy_used=proxy)
    return None


class HeaderMonitor:
    def __init__(self) -> None:
        self.latest: dict[str, Counters] = {}
        self._base: dict[str, Counters] = {}

    def inspect(self, slug: str, vendor_id: int, headers: dict[str, str],
                policy: LicensePolicy | None, meters: MeterStore,
                tolerance: float) -> list[dict[str, Any]]:
        findings: list[dict[str, Any]] = []
        for key in ("deprecation", "sunset"):
            if key in headers and headers[key].strip().lower() not in {"", "false", "?0"}:
                findings.append({"vendor_id": vendor_id, "severity": "medium",
                                 "rule_id": "UPSTREAM_" + key.upper(),
                                 "evidence_redacted": f"Vendor sent the {key} header"})
        if not policy or policy.billing.meter != "requests" or not any(
                k.endswith("-remaining") for k in headers):
            return findings
        with meters.lock:
            state = meters.snapshot(slug)
            sample = counters(headers, state.now, state.monthly_used)
            if not sample:
                return findings
            self.latest[slug] = sample
            # Only compare counters consistent with the real contractual UTC window.
            windows = ((policy.billing.daily_quota, state.seconds_to_day_reset),
                       (policy.billing.monthly_quota, state.seconds_to_month_reset))
            if not any(sample.limit == quota and abs(sample.reset - state.now - reset) <= 2
                       for quota, reset in windows):
                return findings
            base = self._base.get(slug)
            if (not base or base.reset != sample.reset or base.limit != sample.limit
                    or base.proxy_used > sample.proxy_used):
                self._base[slug] = sample
                return findings
            vendor_delta = base.remaining - sample.remaining
            proxy_delta = sample.proxy_used - base.proxy_used
            if vendor_delta < 0 or proxy_delta <= 0:
                return findings
            sample.vendor_delta = vendor_delta
            sample.proxy_delta = proxy_delta
            difference = vendor_delta - proxy_delta
            if abs(difference) * 100 > tolerance * proxy_delta:
                rule = "SHADOW_USAGE_SUSPECTED" if difference > 0 else "USAGE_MISMATCH"
                evidence = f"vendor +{vendor_delta}, proxy +{proxy_delta}"
                findings.append({"vendor_id": vendor_id, "severity": "medium",
                                 "rule_id": rule, "source": "reconciliation",
                                 "evidence_redacted": evidence})
        return findings
