"""Prometheus text metrics for the gate. Admin token required; contains counts only, no keys."""

from __future__ import annotations

import time

from fastapi import APIRouter, Depends, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy import func, select

from app.api.admin import require_admin
from app.db.models import UsageEvent
from app.proxy.policy_engine import compute_metrics

router = APIRouter(prefix="/metrics", tags=["metrics"])
STARTED = time.time()


def _esc(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", " ").replace('"', '\\"')


@router.get("", response_class=PlainTextResponse, dependencies=[Depends(require_admin)])
def metrics(request: Request) -> str:
    st = request.app.state.lg
    lines = [
        "# HELP lg_uptime_seconds Seconds since this gate process started.",
        "# TYPE lg_uptime_seconds gauge",
        f"lg_uptime_seconds {time.time() - STARTED:.0f}",
        "# HELP lg_requests_total Proxied requests by vendor, service and outcome.",
        "# TYPE lg_requests_total counter",
    ]
    with st.sessions() as s:
        rows = s.execute(select(UsageEvent.vendor_id, UsageEvent.service, UsageEvent.outcome,
                                func.count()).group_by(UsageEvent.vendor_id, UsageEvent.service,
                                                       UsageEvent.outcome)).all()
        for vendor_id, service, outcome, count in rows:
            labels = (f'vendor_id="{vendor_id}",service="{_esc(service or "")}",'
                      f'outcome="{_esc(outcome or "")}"')
            lines.append(f"lg_requests_total{{{labels}}} {count}")
        lines += ["# HELP lg_policies_loaded Active approved policies held by the proxy.",
                  "# TYPE lg_policies_loaded gauge", f"lg_policies_loaded {len(st.policies)}"]
    lines += ["# HELP lg_vendor_quota_pct Meter use against the effective quota, per vendor.",
              "# TYPE lg_vendor_quota_pct gauge"]
    for slug, policy in st.policies.items():
        state = st.meters.snapshot(slug, policy.billing.burst_window_seconds or 1)
        value = compute_metrics(policy, state).get("quota_pct")
        if value is not None:
            lines.append(f'lg_vendor_quota_pct{{vendor="{_esc(slug)}"}} {value:.2f}')
    return "\n".join(lines) + "\n"
