"""Last observed vendor leaf expiry. Only the verified upstream stream supplies dates."""
import asyncio
import logging
import ssl
from datetime import UTC, datetime, timedelta
from threading import Lock

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.audit.chain import append_audit
from app.db.models import ComplianceFinding, VendorCertificate

WARNING = "LG-W202"


def status(expiry: datetime, now: datetime) -> str:
    if expiry <= now:
        return "expired"
    return "expiring" if expiry <= now + timedelta(days=30) else "valid"


class CertificateTracker:
    def __init__(self) -> None:
        self._lock = Lock()
        self._writer = Lock()
        self._pending: dict[int, tuple[datetime, datetime]] = {}

    def observe(self, vendor_id: int, response: httpx.Response) -> None:
        stream = response.extensions.get("network_stream")
        if stream is None:
            return
        try:
            tls = stream.get_extra_info("ssl_object")
            if tls is None:
                return
            peer = tls.getpeercert()
            if not peer or not peer.get("notAfter"):
                return
            expiry = datetime.fromtimestamp(ssl.cert_time_to_seconds(peer["notAfter"]), UTC)
        except (OSError, ValueError, TypeError, OverflowError):
            return
        with self._lock:
            self._pending[vendor_id] = expiry, datetime.now(UTC)

    def flush(self, sessions: sessionmaker[Session], *, sweep: bool = False,
              now: datetime | None = None) -> None:
        with self._writer:
            with self._lock:
                pending = self._pending.copy()
            if not pending and not sweep:
                return
            now = now or datetime.now(UTC)
            with sessions() as session, session.no_autoflush:
                ids = set(pending)
                if sweep:
                    ids.update(session.scalars(select(VendorCertificate.vendor_id)))
                for vendor_id in sorted(ids):
                    row = session.get(VendorCertificate, vendor_id)
                    if vendor_id in pending:
                        expiry, observed = pending[vendor_id]
                        if row is None:
                            row = VendorCertificate(vendor_id=vendor_id)
                            session.add(row)
                        row.not_after = expiry.isoformat()
                        row.observed_at = observed.isoformat()
                    if row is None:
                        continue
                    state = status(datetime.fromisoformat(row.not_after), now)
                    finding = session.scalar(select(ComplianceFinding).where(
                        ComplianceFinding.vendor_id == vendor_id,
                        ComplianceFinding.source == "runtime",
                        ComplianceFinding.rule_id == WARNING,
                        ComplianceFinding.status == "open"))
                    if state == "valid" and finding is None:
                        continue
                    if state == "valid":
                        assert finding is not None
                        finding.status = "resolved"
                    else:
                        evidence = f"Last observed leaf {state}, notAfter {row.not_after}"
                        if finding is None:
                            finding = ComplianceFinding(vendor_id=vendor_id, source="runtime",
                                rule_id=WARNING, first_seen=now.isoformat(), status="open")
                            session.add(finding)
                        elif finding.evidence_redacted == evidence:
                            continue
                        finding.severity = "high" if state == "expired" else "medium"
                        finding.evidence_redacted = evidence
                    append_audit(session, actor="certificate-monitor", action="certificate.status",
                                 target=str(vendor_id), details={"status": state,
                                                                "not_after": row.not_after})
                session.commit()
            with self._lock:
                for key, value in pending.items():
                    if self._pending.get(key) == value:
                        del self._pending[key]

    async def run(self, sessions: sessionmaker[Session]) -> None:
        while True:
            await asyncio.sleep(3600)
            try:
                await asyncio.to_thread(self.flush, sessions, sweep=True)
            except SQLAlchemyError:
                logging.getLogger(__name__).warning("Certificate sweep failed")
