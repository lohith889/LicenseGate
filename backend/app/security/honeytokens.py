"""Decoys are never credentials. Record each use and keep one open finding per decoy."""
from threading import Lock
from uuid import uuid4

from sqlalchemy import select

from app.audit.chain import append_audit
from app.db.models import ComplianceFinding, Honeytoken
from app.db.session import utcnow_iso
from app.errors import LGError
from app.security.redaction import DECOY_RE
from app.security.vault import hmac_hash
from app.state import LGState

_lock = Lock()


def digest(st: LGState, raw: str) -> str:
    return hmac_hash(st.settings.key_hmac_secret.get_secret_value(), "decoy\0" + raw)


def register(st: LGState, raw: str) -> str:
    if not DECOY_RE.fullmatch(raw):
        raise LGError(422, "LG_DECOY_FORMAT", "invalid decoy format")
    hashed = digest(st, raw)
    with _lock, st.sessions() as session:
        if session.scalar(select(Honeytoken.id).where(Honeytoken.digest == hashed)):
            raise LGError(409, "LG_DECOY_EXISTS", "decoy already registered")
        row = Honeytoken(id=uuid4().hex, digest=hashed, created_at=utcnow_iso())
        session.add(row)
        append_audit(session, actor="admin-token", action="honeytoken.register",
                     target=str(row.id))
        return row.id


def revoke(st: LGState, identifier: str) -> None:
    with _lock, st.sessions() as session:
        row = session.get(Honeytoken, identifier)
        if row is None:
            raise LGError(404, "LG_DECOY_UNKNOWN", "unknown decoy")
        if row.active:
            row.active = False
            append_audit(session, actor="admin-token", action="honeytoken.revoke",
                         target=str(identifier))


def detect(st: LGState, raw: str) -> None:
    if not DECOY_RE.fullmatch(raw):
        return
    with _lock, st.sessions() as session:
        identifier = session.scalar(select(Honeytoken.id).where(
            Honeytoken.digest == digest(st, raw), Honeytoken.active))
        if identifier is None:
            return
        evidence = f"Registered decoy {identifier} presented at gateway"
        if not session.scalar(select(ComplianceFinding.id).where(
                ComplianceFinding.rule_id == "HONEYTOKEN_USED",
                ComplianceFinding.status == "open",
                ComplianceFinding.evidence_redacted == evidence)):
            session.add(ComplianceFinding(source="runtime", first_seen=utcnow_iso(),
                        severity="high", rule_id="HONEYTOKEN_USED", evidence_redacted=evidence))
        append_audit(session, actor="gateway", action="honeytoken.detected",
                     target=str(identifier))
