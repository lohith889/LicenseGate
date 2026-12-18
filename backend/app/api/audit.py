"""Authenticated local scans and scanner finding triage."""
import asyncio
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock
from typing import Annotated, Any, Literal

import yaml
from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.api.admin import ACTOR, require_admin
from app.audit.chain import append_audit
from app.db.models import ComplianceFinding, ScannerDetail, Vendor
from app.db.session import utcnow_iso
from app.errors import LGError
from app.scanner.incremental import paths
from app.scanner.intake import MAX_ARCHIVE, archive_files, github_zip
from app.scanner.report import Result, build_report
from app.scanner.scan import scan_repository
from app.security.vault import VaultError
from app.state import LGState

router = APIRouter(prefix="/api/audit", dependencies=[Depends(require_admin)])
_writes = Lock()
Status = Literal["open", "acknowledged", "suppressed", "resolved"]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class ScanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    path: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,63}$")
    mode: Literal["full", "incremental"] = "full"
    changed: list[str] = Field(default_factory=list, max_length=10000)
    baseline: list[Digest] = Field(default_factory=list, max_length=50000)
    format: Literal["json", "sarif"] = "json"

    @model_validator(mode="after")
    def validate_mode(self) -> "ScanIn":
        if bool(self.changed) != (self.mode == "incremental"):
            raise ValueError("supply changed paths only for incremental scans")
        if any(not p or "\0" in p for p in self.changed):
            raise ValueError("invalid changed path")
        return self


class Triage(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    status: Status
    reason: Literal["investigating", "false_positive", "accepted_risk", "fixed", "recheck"]
    suppressed_until: AwareDatetime | None = None

    @model_validator(mode="after")
    def validate_expiry(self) -> "Triage":
        if (self.status == "suppressed") != (self.suppressed_until is not None):
            raise ValueError("only suppression requires an expiry")
        if self.suppressed_until and self.suppressed_until <= datetime.now(UTC):
            raise ValueError("suppression must expire in the future")
        return self


class FindingView(BaseModel):
    id: int
    status: Status
    first_seen: str
    last_seen: str
    suppressed_until: str | None
    result: Result


def view(row: ScannerDetail) -> FindingView:
    return FindingView.model_validate({
        "id": row.finding_id, "first_seen": row.finding.first_seen,
        "last_seen": row.last_seen, "status": row.effective_status(),
        "suppressed_until": row.suppressed_until, "result": row.result})


@router.post("/scan")
def run_scan(body: ScanIn, request: Request) -> dict[str, Any]:
    state: LGState = request.app.state.lg
    source = state.settings.scan_roots.get(body.path, "")
    local = Path(source)
    root: Path | dict[str, str] = local
    try:
        if source.startswith("https://"):
            url, _, revision = source.partition("#")
            root = archive_files(asyncio.run(github_zip(url, revision)))
        elif not local.is_absolute() or local == local.parent:
            raise LGError(403, "LG_SCAN_ROOT_DENIED", "repository is not enabled")
        elif local.suffix.lower() == ".zip" and local.is_file() and not local.is_symlink():
            with local.open("rb") as stream:
                root = archive_files(stream.read(MAX_ARCHIVE + 1))
        changed = paths(("\0".join(body.changed) + "\0").encode()) if body.changed else None
        report = build_report(scan_repository(root, body.path, state, changed))
    except (ValueError, OSError, VaultError, yaml.YAMLError, RecursionError) as exc:
        raise LGError(422, "LG_SCAN_FAILED", "check repository and catalog settings") from exc
    previous = set(body.baseline)
    now = utcnow_iso()
    with _writes, state.sessions() as session:
        rows = session.scalars(select(ScannerDetail).options(joinedload(ScannerDetail.finding))
                               .where(ScannerDetail.service == body.path))
        existing = {row.fingerprint: row for row in rows}
        vendors = {slug: key for slug, key in session.execute(select(Vendor.slug, Vendor.id))}
        reopened = []
        for result in report.results:
            result.new = result.fingerprint not in previous
            row = existing.get(result.fingerprint)
            if row is None:
                evidence = f"{result.site.file}:{result.site.line}"
                finding = ComplianceFinding(source="scanner", first_seen=now, status="open",
                                            rule_id=result.rule, severity=result.severity,
                                            vendor_id=vendors.get(result.vendor or ""),
                                            evidence_redacted=evidence[:2000])
                row = ScannerDetail(fingerprint=result.fingerprint, service=body.path,
                                    finding=finding)
                session.add(row)
            elif row.finding.status == "resolved" or row.effective_status() != row.finding.status:
                row.finding.status = "open"
                row.suppressed_until = None
                reopened.append(row.finding_id)
            row.result = result.model_dump()
            row.last_seen = now
        append_audit(session, actor=ACTOR, action="scanner.scan", target=body.path,
                     details={"mode": body.mode, "count": len(report.results),
                              "reopened": reopened})
    return report.sarif() if body.format == "sarif" else report.model_dump()


@router.get("/findings")
def findings(request: Request, service: str | None = None, after: int = Query(0, ge=0),
             limit: int = Query(100, ge=1, le=500)) -> list[FindingView]:
    state: LGState = request.app.state.lg
    query = select(ScannerDetail).options(joinedload(ScannerDetail.finding)).where(
        ScannerDetail.finding_id > after)
    if service is not None:
        query = query.where(ScannerDetail.service == service)
    with state.sessions() as session:
        return [view(r) for r in session.scalars(query.order_by(ScannerDetail.finding_id)
                                                .limit(limit))]


@router.patch("/findings/{finding_id}")
def triage(finding_id: int, body: Triage, request: Request) -> FindingView:
    state: LGState = request.app.state.lg
    with _writes, state.sessions() as session:
        row = session.get(ScannerDetail, finding_id)
        if row is None:
            raise LGError(404, "LG_FINDING_UNKNOWN", "scanner finding not found")
        before = row.effective_status()
        row.finding.status = body.status
        until = body.suppressed_until
        row.suppressed_until = until.astimezone(UTC).isoformat() if until else None
        append_audit(session, actor=str(getattr(request.state, "actor", None) or ACTOR),
                     action="scanner.triage", target=str(finding_id),
                     details={"before": before, "status": body.status, "reason": body.reason,
                              "until": row.suppressed_until})
        return view(row)
