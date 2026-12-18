"""SQLAlchemy models (Phase 1 subset of PLAN.md Section 4.4).

Timestamps that are part of a hash chain are stored as ISO-8601 UTC strings, so the bytes that
were hashed are exactly the bytes stored.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import JSON, Boolean, Float, ForeignKey, Integer, LargeBinary, String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class Base(DeclarativeBase):
    pass


class Vendor(Base):
    __tablename__ = "vendors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    base_url: Mapped[str] = mapped_column(String(512))
    # none | header | bearer | query
    auth_style: Mapped[str] = mapped_column(String(16), default="none")
    auth_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    encrypted_api_key: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    min_tls: Mapped[str] = mapped_column(String(8), default="1.2")
    pin_sha256: Mapped[list[str]] = mapped_column(JSON, default=list)
    ca_bundle: Mapped[str | None] = mapped_column(String(512), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40))


class VendorCertificate(Base):
    __tablename__ = "vendor_certificates"

    vendor_id: Mapped[int] = mapped_column(ForeignKey("vendors.id"), primary_key=True)
    not_after: Mapped[str] = mapped_column(String(40))
    observed_at: Mapped[str] = mapped_column(String(40))


class Honeytoken(Base):
    __tablename__ = "honeytokens"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    digest: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[str] = mapped_column(String(40))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class VirtualKey(Base):
    __tablename__ = "virtual_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(64))
    team: Mapped[str] = mapped_column(String(64))
    service: Mapped[str] = mapped_column(String(64))
    env: Mapped[str] = mapped_column(String(16))
    priority: Mapped[str] = mapped_column(String(16), default="standard")
    expires_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[str] = mapped_column(String(40))


class UsageEvent(Base):
    __tablename__ = "usage_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[str] = mapped_column(String(40))
    request_id: Mapped[str] = mapped_column(String(40))
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"), nullable=True)
    virtual_key_id: Mapped[int | None] = mapped_column(ForeignKey("virtual_keys.id"), nullable=True)
    team: Mapped[str | None] = mapped_column(String(64), nullable=True)
    service: Mapped[str | None] = mapped_column(String(64), nullable=True)
    env: Mapped[str | None] = mapped_column(String(16), nullable=True)
    method: Mapped[str] = mapped_column(String(10))
    endpoint: Mapped[str] = mapped_column(String(512))  # path only; queries can carry keys
    status_code: Mapped[int] = mapped_column(Integer)
    latency_ms: Mapped[int] = mapped_column(Integer)
    outcome: Mapped[str] = mapped_column(String(48))  # forwarded | LG_* error code
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True)


class ConsoleSession(Base):
    """Console sign-in. Only a SHA-256 of the cookie value is stored, never the cookie."""

    __tablename__ = "console_sessions"

    sid_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    role: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(32), default="")
    expires_at: Mapped[float] = mapped_column(Float)  # unix seconds


class AuditEntry(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    ts: Mapped[str] = mapped_column(String(40))
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64))
    target: Mapped[str] = mapped_column(String(128))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    prev_hash: Mapped[str] = mapped_column(String(64))
    entry_hash: Mapped[str] = mapped_column(String(64), unique=True)


class ComplianceFinding(Base):
    __tablename__ = "compliance_findings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    first_seen: Mapped[str] = mapped_column(String(40))
    source: Mapped[str] = mapped_column(String(16))  # runtime | scanner | reconciliation
    vendor_id: Mapped[int | None] = mapped_column(ForeignKey("vendors.id"), nullable=True)
    severity: Mapped[str] = mapped_column(String(16))
    rule_id: Mapped[str] = mapped_column(String(48))
    evidence_redacted: Mapped[str] = mapped_column(String(2000))
    status: Mapped[str] = mapped_column(String(24), default="open")


class ScannerDetail(Base):
    __tablename__ = "scanner_details"

    finding_id: Mapped[int] = mapped_column(ForeignKey("compliance_findings.id"), primary_key=True)
    finding: Mapped[ComplianceFinding] = relationship()
    fingerprint: Mapped[str] = mapped_column(String(64), unique=True)
    service: Mapped[str] = mapped_column(String(64), index=True)
    result: Mapped[dict[str, Any]] = mapped_column(JSON)
    last_seen: Mapped[str] = mapped_column(String(40))
    suppressed_until: Mapped[str | None] = mapped_column(String(40), nullable=True)

    def effective_status(self) -> str:
        if self.finding.status == "suppressed" and (
            not self.suppressed_until
            or datetime.fromisoformat(self.suppressed_until) <= datetime.now(UTC)
        ):
            return "open"
        return self.finding.status


class License(Base):
    """A versioned policy for one vendor (PLAN.md 3.5). Approved versions are immutable."""

    __tablename__ = "licenses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    vendor_slug: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer)
    # draft | in_review | changes_requested | approved | active | rejected | superseded
    status: Mapped[str] = mapped_column(String(24), index=True)
    archetype: Mapped[str] = mapped_column(String(24))
    policy: Mapped[dict[str, Any]] = mapped_column(JSON)
    compiled_policy_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    field_meta: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    confirmed_fields: Mapped[list[str]] = mapped_column(JSON, default=list)
    acknowledged_warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    validator_snapshot: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)
    source_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    source_sha256: Mapped[str] = mapped_column(String(64))
    source_excerpt: Mapped[str] = mapped_column(Text)
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_by: Mapped[str] = mapped_column(String(64))
    approved_by: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    activation_mode: Mapped[str | None] = mapped_column(String(16), nullable=True)
    created_at: Mapped[str] = mapped_column(String(40))
    updated_at: Mapped[str] = mapped_column(String(40))


class PolicyReview(Base):
    """Immutable record of one human decision on a draft."""

    __tablename__ = "policy_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    license_id: Mapped[int] = mapped_column(ForeignKey("licenses.id"), index=True)
    decided_at: Mapped[str] = mapped_column(String(40))
    reviewer: Mapped[str] = mapped_column(String(64))
    # submitted | edited | confirmed | approved | rejected | changes_requested | activated
    decision: Mapped[str] = mapped_column(String(24))
    reason: Mapped[str | None] = mapped_column(String(2000), nullable=True)
    field_edits: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    low_confidence_confirmed: Mapped[list[str]] = mapped_column(JSON, default=list)
    validator_snapshot: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list)


class DeferredRequest(Base):
    """A request held until the vendor's quota window resets (on_limit mode ``defer``).

    The body is encrypted with the vault key: it can carry personal data (an email address).
    Headers are the allow-listed ones only, so no credential is stored here.
    """

    __tablename__ = "deferred_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[str] = mapped_column(String(40))
    due_at: Mapped[str] = mapped_column(String(40), index=True)
    vendor_slug: Mapped[str] = mapped_column(String(64))
    virtual_key_id: Mapped[int] = mapped_column(Integer)
    team: Mapped[str] = mapped_column(String(64))
    service: Mapped[str] = mapped_column(String(64))
    env: Mapped[str] = mapped_column(String(16))
    priority: Mapped[str] = mapped_column(String(16))
    method: Mapped[str] = mapped_column(String(10))
    path: Mapped[str] = mapped_column(String(512))
    query: Mapped[list[list[str]]] = mapped_column(JSON, default=list)
    headers: Mapped[dict[str, str]] = mapped_column(JSON, default=dict)
    body_enc: Mapped[bytes] = mapped_column(LargeBinary)
    status: Mapped[str] = mapped_column(String(16), default="queued", index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    result_status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    finished_at: Mapped[str | None] = mapped_column(String(40), nullable=True)
