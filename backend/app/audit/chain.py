"""Append-only, hash-chained records (audit log and usage events).

Each row stores ``prev_hash`` and ``entry_hash = sha256(prev_hash | canonical_json(payload))``.
Editing or deleting any row breaks every later hash, which :func:`verify_chain` reports.

Appends are serialized with a process lock. That is sufficient for one worker process; multiple
workers on PostgreSQL will need a database-level lock (tracked in PROGRESS.md).
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AuditEntry, UsageEvent
from app.db.session import utcnow_iso

GENESIS = "0" * 64
_LOCK = threading.Lock()

USAGE_FIELDS = (
    "ts", "request_id", "vendor_id", "virtual_key_id", "team", "service", "env",
    "method", "endpoint", "status_code", "latency_ms", "outcome",
)
AUDIT_FIELDS = ("ts", "actor", "action", "target", "details")


def compute_hash(prev_hash: str, payload: dict[str, Any]) -> str:
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(f"{prev_hash}|{body}".encode()).hexdigest()


def _append(session: Session, model: Any,
            fields: tuple[str, ...], values: dict[str, Any]) -> Any:
    with _LOCK:
        last = session.scalars(
            select(model.entry_hash).order_by(model.id.desc()).limit(1)
        ).first()
        prev = last or GENESIS
        payload = {f: values.get(f) for f in fields}
        row = model(**values, prev_hash=prev, entry_hash=compute_hash(prev, payload))
        session.add(row)
        session.commit()
        return row


def append_audit(session: Session, *, actor: str, action: str, target: str,
                 details: dict[str, Any] | None = None) -> AuditEntry:
    values = {"ts": utcnow_iso(), "actor": actor, "action": action, "target": target,
              "details": details or {}}
    entry: AuditEntry = _append(session, AuditEntry, AUDIT_FIELDS, values)
    return entry


def append_usage(session: Session, values: dict[str, Any]) -> UsageEvent:
    event: UsageEvent = _append(session, UsageEvent, USAGE_FIELDS, values)
    return event


@dataclass(frozen=True)
class ChainReport:
    ok: bool
    rows: int
    head: str
    first_bad_id: int | None = None


def verify_chain(session: Session, model: Any) -> ChainReport:
    fields = AUDIT_FIELDS if model is AuditEntry else USAGE_FIELDS
    prev = GENESIS
    count = 0
    for row in session.scalars(select(model).order_by(model.id)):
        count += 1
        payload = {f: getattr(row, f) for f in fields}
        if row.prev_hash != prev or compute_hash(prev, payload) != row.entry_hash:
            return ChainReport(ok=False, rows=count, head=prev, first_bad_id=row.id)
        prev = row.entry_hash
    return ChainReport(ok=True, rows=count, head=prev)
