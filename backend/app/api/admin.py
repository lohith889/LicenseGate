"""Admin API for Phase 1: vendors, virtual keys, findings, usage and audit-chain checks.

Authentication is a single bearer token (``LG_ADMIN_TOKEN``) until Phase 5 adds users and roles.
Every state change writes a hash-chained audit entry. No response ever contains a vendor key,
and a virtual key is returned exactly once, when it is issued.
"""

from __future__ import annotations

import hmac
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, field_validator
from sqlalchemy import select

from app.audit.chain import append_audit, verify_chain
from app.db.models import AuditEntry, ComplianceFinding, UsageEvent, Vendor, VirtualKey
from app.db.session import utcnow_iso
from app.errors import LGError
from app.registry import VendorIn, validate_vendor
from app.security.vault import ENVIRONMENTS, PRIORITIES, hmac_hash, key_prefix, new_virtual_key
from app.state import LGState

ACTOR = "admin-token"


def _state(request: Request) -> LGState:
    st: LGState = request.app.state.lg
    return st


def require_admin(request: Request) -> None:
    st = _state(request)
    auth = request.headers.get("authorization", "")
    expected = st.settings.admin_token.get_secret_value()
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    if not token or not hmac.compare_digest(token.encode(), expected.encode()):
        raise LGError(401, "LG_ADMIN_UNAUTHORIZED", "admin bearer token required")


router = APIRouter(prefix="/api", dependencies=[Depends(require_admin)])


def _vendor_out(v: Vendor) -> dict[str, Any]:
    return {"id": v.id, "slug": v.slug, "base_url": v.base_url, "auth_style": v.auth_style,
            "auth_name": v.auth_name, "has_key": v.encrypted_api_key is not None,
            "min_tls": v.min_tls, "pin_sha256": v.pin_sha256, "is_active": v.is_active}


@router.post("/vendors", status_code=201)
def register_vendor(body: VendorIn, request: Request) -> dict[str, Any]:
    st = _state(request)
    validate_vendor(body)
    with st.sessions() as s:
        if s.scalars(select(Vendor).where(Vendor.slug == body.slug)).first():
            raise LGError(409, "LG_VENDOR_EXISTS", f"vendor '{body.slug}' already exists")
        secret = body.api_key.get_secret_value() if body.api_key else None
        v = Vendor(slug=body.slug, base_url=body.base_url.rstrip("/"),
                   auth_style=body.auth_style, auth_name=body.auth_name,
                   encrypted_api_key=st.vault.encrypt(secret) if secret else None,
                   min_tls=body.min_tls, pin_sha256=body.pin_sha256, ca_bundle=body.ca_bundle,
                   is_active=True, created_at=utcnow_iso())
        s.add(v)
        s.commit()
        append_audit(s, actor=ACTOR, action="vendor.register", target=v.slug,
                     details={"base_url": v.base_url, "auth_style": v.auth_style,
                              "min_tls": v.min_tls, "pinned": bool(v.pin_sha256)})
        return _vendor_out(v)


@router.get("/vendors")
def list_vendors(request: Request) -> list[dict[str, Any]]:
    with _state(request).sessions() as s:
        return [_vendor_out(v) for v in s.scalars(select(Vendor).order_by(Vendor.id))]


class KeyIn(BaseModel):
    team: str
    service: str
    env: str
    priority: str = "standard"
    expires_at: datetime | None = None

    @field_validator("env")
    @classmethod
    def _env(cls, v: str) -> str:
        if v not in ENVIRONMENTS:
            raise ValueError(f"env must be one of {ENVIRONMENTS}")
        return v

    @field_validator("priority")
    @classmethod
    def _priority(cls, v: str) -> str:
        if v not in PRIORITIES:
            raise ValueError(f"priority must be one of {PRIORITIES}")
        return v

    @field_validator("expires_at")
    @classmethod
    def _tz(cls, v: datetime | None) -> datetime | None:
        if v is not None and v.tzinfo is None:
            raise ValueError("expires_at must include a timezone")
        return v


def _key_out(k: VirtualKey) -> dict[str, Any]:
    return {"id": k.id, "prefix": k.prefix, "team": k.team, "service": k.service, "env": k.env,
            "priority": k.priority, "expires_at": k.expires_at, "is_active": k.is_active}


@router.post("/keys", status_code=201)
def issue_key(body: KeyIn, request: Request) -> dict[str, Any]:
    st = _state(request)
    try:
        raw = new_virtual_key(body.env, body.service)
    except ValueError as exc:
        raise LGError(422, "LG_KEY_INPUT", str(exc)) from exc
    with st.sessions() as s:
        k = VirtualKey(key_hash=hmac_hash(st.settings.key_hmac_secret.get_secret_value(), raw),
                       prefix=key_prefix(raw), team=body.team, service=body.service,
                       env=body.env, priority=body.priority,
                       expires_at=body.expires_at.isoformat() if body.expires_at else None,
                       is_active=True, created_at=utcnow_iso())
        s.add(k)
        s.commit()
        append_audit(s, actor=ACTOR, action="key.issue", target=k.prefix,
                     details={"key_id": k.id, "team": k.team, "env": k.env,
                              "priority": k.priority})
        return {**_key_out(k), "key": raw, "note": "store this key now; it is not shown again"}


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: int, request: Request) -> dict[str, Any]:
    st = _state(request)
    with st.sessions() as s:
        k = s.get(VirtualKey, key_id)
        if k is None:
            raise LGError(404, "LG_KEY_UNKNOWN", "no such key")
        k.is_active = False
        s.commit()
        append_audit(s, actor=ACTOR, action="key.revoke", target=k.prefix,
                     details={"key_id": k.id})
        return _key_out(k)


@router.get("/keys")
def list_keys(request: Request) -> list[dict[str, Any]]:
    with _state(request).sessions() as s:
        return [_key_out(k) for k in s.scalars(select(VirtualKey).order_by(VirtualKey.id))]


@router.get("/usage")
def list_usage(request: Request, limit: int = 100) -> list[dict[str, Any]]:
    limit = max(1, min(limit, 1000))
    with _state(request).sessions() as s:
        rows = s.scalars(select(UsageEvent).order_by(UsageEvent.id.desc()).limit(limit))
        return [{c: getattr(r, c) for c in (
            "id", "ts", "request_id", "vendor_id", "virtual_key_id", "team", "service", "env",
            "method", "endpoint", "status_code", "latency_ms", "outcome")} for r in rows]


@router.get("/findings")
def list_findings(request: Request) -> list[dict[str, Any]]:
    with _state(request).sessions() as s:
        rows = s.scalars(select(ComplianceFinding).order_by(ComplianceFinding.id))
        return [{c: getattr(r, c) for c in (
            "id", "first_seen", "source", "vendor_id", "severity", "rule_id",
            "evidence_redacted", "status")} for r in rows]


@router.get("/audit/verify")
def audit_verify(request: Request) -> dict[str, Any]:
    with _state(request).sessions() as s:
        out = {}
        for name, model in (("audit_log", AuditEntry), ("usage_events", UsageEvent)):
            r = verify_chain(s, model)
            out[name] = {"ok": r.ok, "rows": r.rows, "head": r.head, "first_bad_id": r.first_bad_id}
        return out
