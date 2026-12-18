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
