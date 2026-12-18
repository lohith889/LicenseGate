"""Developer onboarding: issue a sandbox key with a developer token (not the admin token)."""

from __future__ import annotations

import hmac
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.audit.chain import append_audit
from app.db.models import VirtualKey
from app.db.session import utcnow_iso
from app.errors import LGError
from app.security.vault import hmac_hash, key_prefix, new_virtual_key
from app.state import LGState


def require_dev(request: Request) -> None:
    st: LGState = request.app.state.lg
    expected = st.settings.dev_token
    auth = request.headers.get("authorization", "")
    token = auth[7:] if auth.lower().startswith("bearer ") else ""
    if expected is None or not token or not hmac.compare_digest(
            token.encode(), expected.get_secret_value().encode()):
        raise LGError(401, "LG_DEV_UNAUTHORIZED", "developer bearer token required")


router = APIRouter(prefix="/api/dev", dependencies=[Depends(require_dev)])


class SandboxIn(BaseModel):
    team: str = Field(min_length=1, max_length=40)
    service: str = Field(min_length=1, max_length=40)


@router.post("/sandbox-key", status_code=201)
def sandbox_key(body: SandboxIn, request: Request) -> dict[str, Any]:
    st: LGState = request.app.state.lg
    try:
        raw = new_virtual_key("dev", body.service)
    except ValueError as exc:
        raise LGError(422, "LG_KEY_INPUT", str(exc)) from exc
    expires = datetime.now(UTC) + timedelta(days=st.settings.sandbox_key_days)
    with st.sessions() as s:
        k = VirtualKey(key_hash=hmac_hash(st.settings.key_hmac_secret.get_secret_value(), raw),
                       prefix=key_prefix(raw), team=body.team, service=body.service, env="dev",
                       priority="batch", expires_at=expires.isoformat(), is_active=True,
                       created_at=utcnow_iso())
        s.add(k)
        s.commit()
        append_audit(s, actor="dev:token", action="key.issue_sandbox", target=k.prefix,
                     details={"key_id": k.id, "team": k.team, "expires_at": k.expires_at})
    return {"id": k.id, "prefix": k.prefix, "env": "dev", "priority": "batch",
            "expires_at": k.expires_at, "daily_request_cap": st.settings.sandbox_daily_requests,
            "key": raw, "note": "sandbox key: capped, expires, never uses the production allowance"}
