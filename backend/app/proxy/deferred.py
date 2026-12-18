"""Deferred requests: queued at 100% of a meter, replayed after the window resets.

A deferred request is replayed through ``core.execute`` like a live one, so the current policy and
meters decide again. If the vendor is still at its limit the request stays queued. A request whose
virtual key was revoked in the meantime is not sent.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from sqlalchemy import select

from app.db.models import DeferredRequest, VirtualKey
from app.db.session import utcnow_iso
from app.errors import LGError
from app.proxy.core import Inbound, KeyIdentity, execute, load_vendor
from app.security.http_client import PinMismatchError
from app.state import LGState

log = logging.getLogger("licensegate.deferred")


def _key_usable(st: LGState, key_id: int) -> bool:
    with st.sessions() as s:
        vk = s.get(VirtualKey, key_id)
        if vk is None or not vk.is_active:
            return False
        return not (vk.expires_at and datetime.fromisoformat(vk.expires_at) <= datetime.now(UTC))


async def drain_deferred(st: LGState, limit: int = 50) -> dict[str, int]:
    """Replay queued requests that are due. Returns counts of what happened."""
    counts = {"sent": 0, "still_deferred": 0, "failed": 0}
    now = utcnow_iso()
    with st.sessions() as s:
        due = [row.id for row in s.scalars(
            select(DeferredRequest).where(DeferredRequest.status == "queued",
                                          DeferredRequest.due_at <= now)
            .order_by(DeferredRequest.id).limit(limit))]
    for row_id in due:
        with st.sessions() as s:
            row = s.get(DeferredRequest, row_id)
            if row is None or row.status != "queued":
                continue
            row.attempts += 1
            result = await _replay(st, row)
            if result == "still_deferred":
                row.due_at = (datetime.now(UTC) + timedelta(seconds=60)).isoformat(
                    timespec="microseconds")
            elif result == "failed" and row.attempts < 5:
                row.due_at = (datetime.now(UTC) + timedelta(seconds=60)).isoformat(
                    timespec="microseconds")
            else:
                row.status = "sent" if result == "sent" else "failed"
                row.finished_at = utcnow_iso()
            s.commit()
            counts[result if result in counts else "failed"] += 1
    return counts


async def _replay(st: LGState, row: DeferredRequest) -> str:
    if not _key_usable(st, row.virtual_key_id):
        row.result_status = 401
        row.attempts = 5
        return "failed"
    ident = KeyIdentity(row.virtual_key_id, row.team, row.service, row.env, row.priority)
    inbound = Inbound(row.method, row.path, [(k, v) for k, v in row.query], dict(row.headers),
                      st.vault.unseal(row.body_enc))
    try:
        rec = load_vendor(st, row.vendor_slug)
        outcome = await execute(st, ident, rec, inbound, uuid.uuid4().hex, replay=True)
    except (LGError, httpx.HTTPError, PinMismatchError) as exc:
        log.warning("deferred request %s not sent: %s", row.id, type(exc).__name__)
        return "failed"
    if outcome.label == "still_deferred":
        return "still_deferred"
    row.result_status = outcome.status
    return "sent" if outcome.status < 500 else "failed"


async def drain_loop(st: LGState, interval: float) -> None:
    while True:
        await asyncio.sleep(interval)
        try:
            await drain_deferred(st)
        except Exception:  # keep draining; one bad row must not stop the loop
            log.exception("deferred drain failed")


def queue_view(row: DeferredRequest) -> dict[str, Any]:
    return {"id": row.id, "vendor": row.vendor_slug, "service": row.service, "env": row.env,
            "method": row.method, "path": row.path, "status": row.status,
            "attempts": row.attempts, "created_at": row.created_at, "due_at": row.due_at,
            "result_status": row.result_status, "finished_at": row.finished_at}
