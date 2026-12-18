"""Console operations: thin, role-checked wrappers over the admin, review and scanner functions.

Each route calls the same function the admin API uses, so validation and audit behave the same.
The acting person is ``request.state.actor`` (``role:name``), set by the console session.
Review work needs ``reviewer``; activation, limit behavior, overrides and key changes need
``admin``.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import func, select

from app.api import admin, audit, licenses
from app.db.models import VirtualKey
from app.errors import LGError

Guard = Callable[[str], Any]


def install_ops(router: APIRouter, at_least: Guard) -> None:
    viewer, reviewer, operator = at_least("viewer"), at_least("reviewer"), at_least("admin")

    # ---- read views ----
    @router.get("/meters/{vendor}", dependencies=[Depends(viewer)])
    def meters(vendor: str, request: Request) -> dict[str, Any]:
        return admin.vendor_meters(vendor, request)

    @router.get("/findings", dependencies=[Depends(viewer)])
    def findings(request: Request, after: int = 0, limit: int = 100) -> list[Any]:
        return audit.findings(request, None, max(after, 0), max(1, min(limit, 500)))

    @router.get("/api-bom", dependencies=[Depends(reviewer)])
    def api_bom(request: Request) -> Any:
        return admin.api_bom(request)

    @router.get("/deferred", dependencies=[Depends(viewer)])
    def deferred(request: Request) -> list[dict[str, Any]]:
        return admin.list_deferred(request, None)

    @router.get("/impact/{vendor}", dependencies=[Depends(viewer)])
    def impact(vendor: str, request: Request, hours: int = 24) -> dict[str, Any]:
        """Served versus refused traffic for one vendor, and the metered spend, over a window."""
        from app.db.models import UsageEvent, Vendor
        from app.proxy.replay import was_refused

        hours = max(1, min(hours, 24 * 14))
        since = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
        with request.app.state.lg.sessions() as db:
            rows = db.execute(
                select(UsageEvent.outcome, func.count()).join(
                    Vendor, UsageEvent.vendor_id == Vendor.id).where(
                    Vendor.slug == vendor, UsageEvent.ts >= since).group_by(UsageEvent.outcome)
            ).all()
        refused = sum(n for label, n in rows if was_refused(label))
        total = sum(n for _, n in rows)
        spend = request.app.state.lg.meters.snapshot(vendor).spend_usd
        return {"vendor": vendor, "hours": hours, "requests": total, "refused": refused,
                "served": total - refused, "spend_usd_this_month": spend,
                "by_outcome": {label: n for label, n in rows}}

    @router.get("/limits-overview", dependencies=[Depends(viewer)])
    def limits_overview(request: Request) -> list[dict[str, Any]]:
        """Per-vendor meter %, rule cost savings, and 100% alert status for the console."""
        from app.db.models import License, UsageEvent, Vendor

        st = request.app.state.lg
        now = datetime.now(UTC)
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        month_start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0).isoformat()
        out: list[dict[str, Any]] = []
        with st.sessions() as db:
            active_rows = list(db.scalars(
                select(License).where(License.status == "active").order_by(License.vendor_slug)))
            for lic in active_rows:
                slug = lic.vendor_slug
                pol = st.policies.get(slug)
                if pol is None:
                    continue
                mode = lic.activation_mode or "observe"
                billing = pol.billing
                snap = st.meters.snapshot(slug)
                allowance = billing.internal_allowance or {}
                if billing.daily_quota is not None or "daily" in allowance:
                    quota: float | None = float(allowance.get("daily", billing.daily_quota or 0))
                    used = float(snap.daily_used)
                    window = "day"
                    since = day_start
                elif billing.monthly_quota is not None or "monthly" in allowance:
                    quota = float(allowance.get("monthly", billing.monthly_quota or 0))
                    used = float(snap.monthly_used)
                    window = "month"
                    since = month_start
                else:
                    quota = None
                    used = float(snap.daily_used)
                    window = None
                    since = day_start
                pct = round((used / quota) * 100, 1) if quota and quota > 0 else None
                rows = db.execute(
                    select(UsageEvent.outcome, func.count())
                    .join(Vendor, UsageEvent.vendor_id == Vendor.id)
                    .where(Vendor.slug == slug, UsageEvent.ts >= since)
                    .group_by(UsageEvent.outcome)
                ).all()
                cache_hits = sum(n for o, n in rows if o == "cache_hit")
                shed = sum(n for o, n in rows if o.startswith("enforced:shed"))
                deferred = sum(n for o, n in rows
                               if o.startswith("enforced:defer") or o == "still_deferred")
                blocked = sum(n for o, n in rows
                              if o.startswith(("enforced:block", "enforced:require_approval",
                                               "enforced:degrade")))
                overage = int(max(0, used - quota)) if quota is not None else 0
                per_1k = billing.overage_per_1k_usd
                unit = (per_1k / 1000.0) if per_1k is not None else None
                def _usd(count: int, u: float | None = unit) -> float | None:
                    return round(count * u, 4) if u is not None else None
                on_limit_mode = pol.on_limit.mode
                needs_attention = (
                    mode == "enforce"
                    and pct is not None
                    and pct >= 100.0
                    and on_limit_mode in ("require_approval", "block", "degrade", "defer")
                )
                import re as _re

                rules_state: list[dict[str, Any]] = []
                for rule in pol.enforcement_rules:
                    m = _re.search(r"quota_pct\s*>=\s*(\d+(?:\.\d+)?)", rule.when)
                    thresh = float(m.group(1)) if m else None
                    active = (
                        pct is not None and thresh is not None and pct >= thresh
                        and (pct < 100.0 or rule.action in ("alert", "enable_cache", "shed"))
                    )
                    rules_state.append({
                        "when": rule.when,
                        "action": rule.action,
                        "params": rule.params,
                        "threshold_pct": thresh,
                        "active": active,
                    })
                out.append({
                    "license_id": lic.id,
                    "vendor": slug,
                    "version": lic.version,
                    "mode": mode,
                    "window": window,
                    "used": int(used),
                    "quota": int(quota) if quota is not None else None,
                    "pct": pct,
                    "on_limit_mode": on_limit_mode,
                    "on_limit_active": pct is not None and pct >= 100.0,
                    "overage_cap_pct": pol.on_limit.overage_cap_pct,
                    "overage_cap_usd": pol.on_limit.overage_cap_usd,
                    "needs_attention": needs_attention,
                    "unit_cost_usd": unit,
                    "cache_hits": cache_hits,
                    "shed_count": shed,
                    "deferred_count": deferred,
                    "blocked_count": blocked,
                    "overage_count": overage,
                    "saved_by_cache_usd": _usd(cache_hits),
                    "saved_by_shed_usd": _usd(shed),
                    "saved_by_limit_usd": _usd(blocked + deferred),
                    "total_saved_usd": _usd(cache_hits + shed + blocked + deferred),
                    "overage_cost_usd": _usd(overage),
                    "rules": rules_state,
                })
        return out

    # ---- scanner triage ----
    @router.patch("/findings/{finding_id}", dependencies=[Depends(reviewer)])
    def triage(finding_id: int, body: audit.Triage, request: Request) -> Any:
        return audit.triage(finding_id, body, request)

    # ---- policy review ----
    @router.get("/licenses/drafts", dependencies=[Depends(reviewer)])
    def drafts(request: Request, status: str | None = None) -> list[dict[str, Any]]:
        return licenses.drafts(request, status)

    @router.get("/licenses/active", dependencies=[Depends(viewer)])
    def active(request: Request) -> list[dict[str, Any]]:
        return licenses.active(request)

    @router.get("/licenses/{license_id}/review", dependencies=[Depends(reviewer)])
    def review_panel(license_id: int, request: Request) -> dict[str, Any]:
        return licenses.review_panel(license_id, request)

    @router.get("/licenses/{license_id}/what-if", dependencies=[Depends(reviewer)])
    def what_if(license_id: int, request: Request, hours: int = 24) -> dict[str, Any]:
        return licenses.what_if(license_id, request, hours)

    @router.patch("/licenses/{license_id}", dependencies=[Depends(reviewer)])
    def edit(license_id: int, body: licenses.EditIn, request: Request) -> dict[str, Any]:
        return licenses.edit_license(license_id, body, request)

    @router.post("/licenses/{license_id}/confirm", dependencies=[Depends(reviewer)])
    def confirm(license_id: int, body: licenses.ConfirmIn, request: Request) -> dict[str, Any]:
        return licenses.confirm_fields(license_id, body, request)

    @router.post("/licenses/{license_id}/submit", dependencies=[Depends(reviewer)])
    def submit(license_id: int, request: Request) -> dict[str, Any]:
        return licenses.submit_license(license_id, request)

    @router.post("/licenses/{license_id}/approve", dependencies=[Depends(reviewer)])
    def approve(license_id: int, request: Request,
                body: licenses.ApproveIn | None = None) -> dict[str, Any]:
        return licenses.approve_license(license_id, request, body)

    @router.post("/licenses/{license_id}/reject", dependencies=[Depends(reviewer)])
    def reject(license_id: int, request: Request,
               body: licenses.ReasonIn | None = None) -> dict[str, Any]:
        return licenses.reject_license(license_id, request, body)

    @router.post("/licenses/{license_id}/request-changes", dependencies=[Depends(reviewer)])
    def request_changes(license_id: int, request: Request,
                        body: licenses.ReasonIn | None = None) -> dict[str, Any]:
        return licenses.request_changes(license_id, request, body)

    # ---- operator controls (admin) ----
    @router.post("/licenses/{license_id}/activate", dependencies=[Depends(operator)])
    def activate(license_id: int, request: Request,
                 body: licenses.ActivateIn | None = None) -> dict[str, Any]:
        return licenses.activate_license(license_id, request, body)

    @router.post("/licenses/{license_id}/retire", dependencies=[Depends(operator)])
    def retire(license_id: int, request: Request,
               body: licenses.ReasonIn | None = None) -> dict[str, Any]:
        return licenses.retire_license(license_id, request, body)

    @router.post("/licenses/{license_id}/mode", dependencies=[Depends(operator)])
    def mode(license_id: int, body: licenses.ActivateIn, request: Request) -> dict[str, Any]:
        return licenses.change_mode(license_id, body, request)

    @router.post("/licenses/{license_id}/limit-behavior", dependencies=[Depends(operator)])
    def limit_behavior(license_id: int, body: licenses.LimitBehaviorIn,
                       request: Request) -> dict[str, Any]:
        return licenses.change_limit_behavior(license_id, body, request)

    @router.post("/licenses/{license_id}/override", dependencies=[Depends(operator)])
    def set_override(license_id: int, body: licenses.OverrideIn,
                     request: Request) -> dict[str, Any]:
        return licenses.set_override(license_id, body, request)

    @router.delete("/licenses/{license_id}/override", dependencies=[Depends(operator)])
    def clear_override(license_id: int, request: Request) -> dict[str, Any]:
        return licenses.clear_override(license_id, request)

    # ---- vendor onboarding & offline LLM compiler (admin) ----
    @router.post("/vendors", status_code=201, dependencies=[Depends(operator)])
    def register_vendor(body: admin.VendorIn, request: Request) -> dict[str, Any]:
        return admin.register_vendor(body, request)

    @router.post("/licenses/compile", status_code=201, dependencies=[Depends(operator)])
    async def compile_license(body: licenses.CompileIn, request: Request) -> dict[str, Any]:
        return await licenses.compile_license(body, request)

    @router.post("/licenses/compile-pdf", status_code=201, dependencies=[Depends(operator)])
    async def compile_pdf(request: Request, vendor_slug: str, base_url: str,
                          criticality: str = "standard") -> dict[str, Any]:
        return await licenses.compile_pdf(request, vendor_slug, base_url, criticality)

    @router.post("/licenses/{license_id}/re-extract", status_code=201,
                 dependencies=[Depends(operator)])
    async def re_extract(license_id: int, request: Request,
                         body: licenses.ReExtractIn | None = None) -> dict[str, Any]:
        return await licenses.re_extract(license_id, request, body)

    # ---- virtual keys (admin). The raw key is in the response of issue and rotate only. ----
    @router.post("/keys", status_code=201, dependencies=[Depends(operator)])
    def issue(body: admin.KeyIn, request: Request) -> dict[str, Any]:
        return admin.issue_key(body, request)

    @router.post("/keys/{key_id}/rotate", status_code=201, dependencies=[Depends(operator)])
    def rotate(key_id: int, request: Request) -> dict[str, Any]:
        with request.app.state.lg.sessions() as db:
            old = db.scalars(select(VirtualKey).where(VirtualKey.id == key_id)).first()
            if old is None or not old.is_active:
                raise LGError(404, "LG_KEY_UNKNOWN", "no such active key")
            body = admin.KeyIn(team=old.team, service=old.service, env=old.env,
                               priority=old.priority, expires_at=None)
        new = admin.issue_key(body, request)
        admin.revoke_key(key_id, request)
        return {**new, "replaced_key_id": key_id}
