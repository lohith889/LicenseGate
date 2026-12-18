"""Allow-listed inventory of registered vendors and recorded proxy requests."""
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from pydantic import BaseModel
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from app.analytics.certificates import status
from app.compiler.schema import LicensePolicy
from app.db.models import (
    ComplianceFinding,
    License,
    ScannerDetail,
    UsageEvent,
    Vendor,
    VendorCertificate,
)
from app.security.redaction import REDACTOR


class Certificate(BaseModel):
    observed_at: datetime
    not_after: datetime
    status: str


class Consumer(BaseModel):
    team: str
    service: str
    environment: str
    logged_requests: int


class PolicySummary(BaseModel):
    version: int
    digest: str | None
    mode: str
    renewal_date: date | None
    meter: str
    daily_quota: int | None
    monthly_quota: int | None
    on_limit: str
    max_cache_ttl_seconds: int
    allow_ai_forwarding: bool
    pii_allowed: bool


class Component(BaseModel):
    vendor: str
    host: str
    enabled: bool
    minimum_tls: str
    pinned: bool
    certificate: Certificate | None = None
    policy: PolicySummary | None = None
    consumers: list[Consumer] = []
    open_findings: int = 0


class Inventory(BaseModel):
    version: int = 1
    generated_at: datetime
    vendors: list[Component]


def inventory(session: Session) -> Inventory:
    now = datetime.now(UTC)
    components = {}
    for vendor in session.scalars(select(Vendor).order_by(Vendor.slug)):
        components[vendor.id] = Component(
            vendor=REDACTOR.redact(vendor.slug),
            host=REDACTOR.redact(urlsplit(vendor.base_url).hostname or ""),
            enabled=vendor.is_active, minimum_tls=vendor.min_tls, pinned=bool(vendor.pin_sha256))
    for cert in session.scalars(select(VendorCertificate)):
        expiry = datetime.fromisoformat(cert.not_after)
        components[cert.vendor_id].certificate = Certificate(
            observed_at=datetime.fromisoformat(cert.observed_at), not_after=expiry,
            status=status(expiry, now))
    active = select(Vendor.id, License).join(
        License, License.vendor_slug == Vendor.slug).where(
            License.status == "active", License.approved_by.is_not(None))
    for vendor_id, row in session.execute(active):
        if not row.compiled_policy_json:
            continue
        policy = LicensePolicy.model_validate(row.compiled_policy_json)
        inv = policy.legal_invariants
        components[vendor_id].policy = PolicySummary(
            version=row.version, digest=row.version_hash, mode=row.activation_mode or "observe",
            renewal_date=policy.renewal_date, meter=policy.billing.meter,
            daily_quota=policy.billing.daily_quota, monthly_quota=policy.billing.monthly_quota,
            on_limit=policy.on_limit.mode, max_cache_ttl_seconds=inv.max_cache_ttl_seconds,
            allow_ai_forwarding=inv.allow_ai_forwarding, pii_allowed=inv.pii_allowed)
    dims = (UsageEvent.vendor_id, UsageEvent.team, UsageEvent.service, UsageEvent.env)
    for key, team, service, env, count in session.execute(
            select(*dims, func.count()).group_by(*dims).order_by(*dims)):
        if key in components and team and service and env:
            components[key].consumers.append(Consumer(
                team=REDACTOR.redact(team), service=REDACTOR.redact(service),
                environment=REDACTOR.redact(env), logged_requests=count))
    active_findings = or_(ComplianceFinding.status == "open", and_(
        ComplianceFinding.status == "suppressed",
        ScannerDetail.suppressed_until <= now.isoformat()))
    for key, count in session.execute(select(ComplianceFinding.vendor_id, func.count())
            .outerjoin(ScannerDetail).where(active_findings).group_by(ComplianceFinding.vendor_id)):
        if key in components:
            components[key].open_findings = count
    return Inventory(generated_at=now, vendors=list(components.values()))
