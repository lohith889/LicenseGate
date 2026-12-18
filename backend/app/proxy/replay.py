"""What-if replay: run recent recorded requests through a policy with the pure decision engine.

Nothing is sent to a vendor and no live meter is touched. Limits of the replay (also shown to
the reviewer): cache hits, failover and model downgrade are not simulated, every recorded request
counts as one vendor request, and upstream 429 history is not replayed.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compiler.schema import LicensePolicy
from app.db.models import UsageEvent, Vendor, VirtualKey
from app.proxy.meters import MeterStore
from app.proxy.policy_engine import RequestCtx, decide


@dataclass(frozen=True)
class Recorded:
    ts: str
    env: str
    priority: str
    team: str
    service: str
    method: str
    path: str
    label: str  # what actually happened (usage_events.outcome)


REFUSAL_PREFIXES = ("block:", "shed:", "throttle:", "defer:", "require_approval:")


def was_refused(label: str) -> bool:
    return label.startswith(REFUSAL_PREFIXES)


def replay(events: Sequence[Recorded], policy: LicensePolicy) -> dict[str, Any]:
    clock = [0.0]
    meters = MeterStore(clock=lambda: clock[0])
    vendor = policy.vendor
    window = policy.billing.burst_window_seconds or 1
    would: Counter[str] = Counter()
    by_service: Counter[str] = Counter()
    actually_refused = changed = 0
    for e in sorted(events, key=lambda r: r.ts):
        clock[0] = datetime.fromisoformat(e.ts).timestamp()
        ctx = RequestCtx(vendor, e.env, e.priority, e.team, e.service, e.method, e.path)
        with meters.lock:
            decision = decide(ctx, meters.snapshot(vendor, window), policy)
            if not decision.refuses:
                meters.record_request(vendor)
        would[decision.label] += 1
        refused_now = was_refused(e.label)
        actually_refused += refused_now
        if decision.refuses:
            by_service[e.service] += 1
        if decision.refuses != refused_now:
            changed += 1
    refused = sum(n for label, n in would.items() if was_refused(label))
    return {"requests": len(events), "would_refuse": refused,
            "would_allow": len(events) - refused, "actually_refused": actually_refused,
            "decisions_that_change": changed, "by_decision": dict(would.most_common()),
            "refused_by_service": dict(by_service.most_common()),
            "not_simulated": ["cache hits", "failover", "model downgrade",
                              "upstream 429 history"]}


def recorded_from(rows: Iterable[tuple[Any, str | None]]) -> list[Recorded]:
    return [Recorded(e.ts, e.env or "prod", priority or "standard", e.team or "", e.service or "",
                     e.method, e.endpoint, e.outcome) for e, priority in rows]


def recent(s: Session, policy: LicensePolicy, hours: int) -> dict[str, Any]:
    since = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
    rows = s.execute(
        select(UsageEvent, VirtualKey.priority)
        .join(Vendor, UsageEvent.vendor_id == Vendor.id)
        .outerjoin(VirtualKey, UsageEvent.virtual_key_id == VirtualKey.id)
        .where(Vendor.slug == policy.vendor, UsageEvent.ts >= since)
        .order_by(UsageEvent.id).limit(20001)).all()
    out = replay(recorded_from(rows[:20000]), policy)
    return {**out, "truncated": len(rows) > 20000}
