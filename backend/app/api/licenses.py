"""Policy compile and review endpoints (PLAN.md 4.5). Authentication is the admin token; the actor
name comes from the ``X-LG-Actor`` header (default ``admin``) until Phase 5 adds real users.
"""

from __future__ import annotations

import hashlib
from typing import Any

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.admin import require_admin
from app.compiler import review
from app.compiler.extractor import ExtractionError, GroqClient, LLMClient, extract_draft
from app.compiler.fetch import FetchError, fetch_text
from app.compiler.pdf import MAX_PDF_BYTES, PdfError, pdf_to_text
from app.compiler.policy_store import active_policies, refresh
from app.compiler.validator import parse_policy, validate_policy
from app.db.models import License, PolicyReview, Vendor
from app.errors import LGError
from app.state import LGState

router = APIRouter(prefix="/api/licenses", dependencies=[Depends(require_admin)])


def _st(request: Request) -> LGState:
    st: LGState = request.app.state.lg
    return st


def _actor(request: Request) -> str:
    # A console session sets request.state.actor; the admin token uses the header.
    return (getattr(request.state, "actor", None) or request.headers.get("x-lg-actor")
            or "admin")[:64]


def _llm(st: LGState) -> LLMClient:
    if st.llm_factory is not None:
        client: LLMClient = st.llm_factory()
        return client
    key = st.settings.groq_api_key
    if key is None:
        raise LGError(503, "LG_LLM_NOT_CONFIGURED", "LG_GROQ_API_KEY is not set")
    return GroqClient(key.get_secret_value(), st.settings.groq_model)


class CompileIn(BaseModel):
    vendor_slug: str
    base_url: str
    source_url: str | None = None
    source_text: str | None = Field(default=None, max_length=400_000)
    criticality: str = "standard"


async def _compile(st: LGState, body: CompileIn, actor: str, parent_id: int | None = None
                   ) -> License:
    if bool(body.source_url) == bool(body.source_text):
        raise LGError(422, "LG_SOURCE_INPUT", "give exactly one of source_url or source_text")
    if body.criticality not in ("critical", "standard", "optional"):
        raise LGError(422, "LG_INPUT_INVALID", "criticality must be critical, standard or optional")
    try:
        text = body.source_text or await fetch_text(body.source_url or "")
    except FetchError as exc:
        raise LGError(422, exc.code, str(exc)) from exc
    llm = _llm(st)
    try:
        draft, excerpt = await extract_draft(body.vendor_slug, body.base_url, text, llm,
                                             criticality=body.criticality)
    except ExtractionError as exc:
        raise LGError(502 if exc.code.startswith("LG_LLM") else 422, exc.code, str(exc)) from exc
    finally:
        closer = getattr(llm, "aclose", None)
        if closer is not None:
            await closer()
    with st.sessions() as s:
        return review.create_draft(
            s, slug=body.vendor_slug, draft=draft, excerpt=excerpt, source_url=body.source_url,
            source_sha256=hashlib.sha256(text.encode()).hexdigest(), created_by=actor,
            parent_id=parent_id)


def _brief(lic: License) -> dict[str, Any]:
    return {"id": lic.id, "vendor": lic.vendor_slug, "version": lic.version, "status": lic.status,
            "archetype": lic.archetype, "created_by": lic.created_by,
            "approved_by": lic.approved_by, "activation_mode": lic.activation_mode,
            "issues": lic.validator_snapshot}


@router.post("/compile", status_code=201)
async def compile_license(body: CompileIn, request: Request) -> dict[str, Any]:
    st = _st(request)
    lic = await _compile(st, body, _actor(request))
    with st.sessions() as s:
        return review.review_view(s, review.get_license(s, lic.id))


@router.post("/compile-pdf", status_code=201)
async def compile_pdf(request: Request, vendor_slug: str, base_url: str,
                      criticality: str = "standard") -> dict[str, Any]:
    """Compile from an uploaded PDF (raw body, ``Content-Type: application/pdf``).

    Only the PDF's text layer is read; scanned PDFs are refused with a clear error.
    """
    declared = request.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > MAX_PDF_BYTES:
        raise LGError(413, "LG_PDF_TOO_LARGE", f"the PDF exceeds {MAX_PDF_BYTES} bytes")
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > MAX_PDF_BYTES:
            raise LGError(413, "LG_PDF_TOO_LARGE", f"the PDF exceeds {MAX_PDF_BYTES} bytes")
        chunks.append(chunk)
    try:
        text = await pdf_to_text(b"".join(chunks))
    except PdfError as exc:
        raise LGError(422, exc.code, str(exc)) from exc
    st = _st(request)
    lic = await _compile(st, CompileIn(vendor_slug=vendor_slug, base_url=base_url,
                                       source_text=text, criticality=criticality), _actor(request))
    with st.sessions() as s:
        return review.review_view(s, review.get_license(s, lic.id))


@router.post("/validate")
def validate_only(policy: dict[str, Any], request: Request) -> dict[str, Any]:
    """Dry run: parse and validate a policy without storing anything."""
    st = _st(request)
    parsed, issues = parse_policy(policy)
    if parsed is not None:
        with st.sessions() as s:
            issues = validate_policy(parsed, active_policies(s))
    return {"valid": not any(i.severity == "error" for i in issues),
            "issues": [i.as_dict() for i in issues]}


@router.get("/drafts")
def drafts(request: Request, status: str | None = None) -> list[dict[str, Any]]:
    wanted = (status,) if status else ("draft", "in_review", "changes_requested", "approved")
    with _st(request).sessions() as s:
        rows = s.scalars(select(License).where(License.status.in_(wanted)).order_by(License.id))
        return [_brief(r) for r in rows]


@router.get("/active")
def active(request: Request) -> list[dict[str, Any]]:
    with _st(request).sessions() as s:
        rows = s.scalars(select(License).where(License.status == "active"))
        return [_brief(r) for r in rows]


@router.get("/{license_id}/review")
def review_panel(license_id: int, request: Request) -> dict[str, Any]:
    with _st(request).sessions() as s:
        lic = review.get_license(s, license_id)
        view = review.review_view(s, lic)
        view["diff_against_active"] = review.diff_against_active(s, lic)
        view["source_excerpt"] = lic.source_excerpt
        view["history"] = [
            {"decided_at": r.decided_at, "reviewer": r.reviewer, "decision": r.decision,
             "reason": r.reason, "field_edits": r.field_edits}
            for r in s.scalars(select(PolicyReview).where(PolicyReview.license_id == license_id)
                               .order_by(PolicyReview.id))]
        return view


@router.get("/{license_id}/what-if")
def what_if(license_id: int, request: Request, hours: int = 24) -> dict[str, Any]:
    """Replay recent recorded requests for this vendor through the draft policy."""
    from datetime import UTC, datetime, timedelta

    from app.db.models import UsageEvent, Vendor, VirtualKey
    from app.proxy.replay import recorded_from, replay

    hours = max(1, min(hours, 24 * 14))
    with _st(request).sessions() as s:
        lic = review.get_license(s, license_id)
        policy, _issues = parse_policy(lic.policy)
        if policy is None:
            raise LGError(422, "LG_POLICY_INVALID", "the draft does not pass schema validation")
        since = (datetime.now(UTC) - timedelta(hours=hours)).isoformat()
        rows = s.execute(
            select(UsageEvent, VirtualKey.priority)
            .join(Vendor, UsageEvent.vendor_id == Vendor.id)
            .outerjoin(VirtualKey, UsageEvent.virtual_key_id == VirtualKey.id)
            .where(Vendor.slug == lic.vendor_slug, UsageEvent.ts >= since)
            .order_by(UsageEvent.id).limit(20000)).all()
        out = replay(recorded_from(rows), policy)
        return {**out, "vendor": lic.vendor_slug, "hours": hours, "license_id": license_id}


class EditIn(BaseModel):
    changes: dict[str, Any]


@router.patch("/{license_id}")
def edit_license(license_id: int, body: EditIn, request: Request) -> dict[str, Any]:
    with _st(request).sessions() as s:
        lic = review.edit(s, license_id, _actor(request), body.changes)
        return review.review_view(s, lic)


class ConfirmIn(BaseModel):
    fields: list[str]


@router.post("/{license_id}/confirm")
def confirm_fields(license_id: int, body: ConfirmIn, request: Request) -> dict[str, Any]:
    with _st(request).sessions() as s:
        return review.review_view(s, review.confirm(s, license_id, _actor(request), body.fields))


@router.post("/{license_id}/submit")
def submit_license(license_id: int, request: Request) -> dict[str, Any]:
    with _st(request).sessions() as s:
        return _brief(review.submit(s, license_id, _actor(request)))


class ApproveIn(BaseModel):
    acknowledge_warnings: list[str] = Field(default_factory=list)


@router.post("/{license_id}/approve")
def approve_license(license_id: int, request: Request,
                    body: ApproveIn | None = None) -> dict[str, Any]:
    st = _st(request)
    with st.sessions() as s:
        lic = review.approve(s, license_id, _actor(request), four_eyes=st.settings.four_eyes,
                             acknowledge_warnings=(body.acknowledge_warnings if body else []))
        return _brief(lic)


class ReasonIn(BaseModel):
    reason: str | None = None


@router.post("/{license_id}/reject")
def reject_license(license_id: int, request: Request, body: ReasonIn | None = None
                   ) -> dict[str, Any]:
    with _st(request).sessions() as s:
        return _brief(review.reject(s, license_id, _actor(request), body.reason if body else None))


@router.post("/{license_id}/request-changes")
def request_changes(license_id: int, request: Request, body: ReasonIn | None = None
                    ) -> dict[str, Any]:
    with _st(request).sessions() as s:
        return _brief(review.request_changes(s, license_id, _actor(request),
                                             body.reason if body else None))


class ActivateIn(BaseModel):
    mode: str = "observe"


@router.post("/{license_id}/activate")
def activate_license(license_id: int, request: Request, body: ActivateIn | None = None
                     ) -> dict[str, Any]:
    st = _st(request)
    with st.sessions() as s:
        lic = review.activate(s, license_id, _actor(request), body.mode if body else "observe")
        refresh(s, st.policies, st.policy_modes)
        return _brief(lic)


@router.post("/{license_id}/retire")
def retire_license(license_id: int, request: Request, body: ReasonIn | None = None
                   ) -> dict[str, Any]:
    """Take an active policy out of service without a replacement. Admin only (see console)."""
    st = _st(request)
    with st.sessions() as s:
        lic = review.retire(s, license_id, _actor(request), body.reason if body else None)
        refresh(s, st.policies, st.policy_modes)
        return _brief(lic)


@router.post("/{license_id}/mode")
def change_mode(license_id: int, body: ActivateIn, request: Request) -> dict[str, Any]:
    st = _st(request)
    with st.sessions() as s:
        lic = review.set_mode(s, license_id, _actor(request), body.mode)
        refresh(s, st.policies, st.policy_modes)
        return _brief(lic)


class LimitBehaviorIn(BaseModel):
    mode: str
    reason: str
    params: dict[str, Any] = Field(default_factory=dict)
    overage_cap_usd: float | None = None
    overage_cap_pct: float | None = None
    then: list[dict[str, Any]] = Field(default_factory=list)
    acknowledge_block_without_cap: bool = False


@router.post("/{license_id}/limit-behavior")
def change_limit_behavior(license_id: int, body: LimitBehaviorIn, request: Request
                          ) -> dict[str, Any]:
    """What happens at 100% of the meter. Takes effect on the next request."""
    st = _st(request)
    on_limit = body.model_dump(exclude={"reason"}, exclude_none=True)
    with st.sessions() as s:
        lic = review.change_limit_behavior(s, license_id, _actor(request), on_limit, body.reason)
        refresh(s, st.policies, st.policy_modes)
        return _brief(lic)


class OverrideIn(BaseModel):
    mode: str
    minutes: int
    reason: str
    params: dict[str, Any] = Field(default_factory=dict)


@router.post("/{license_id}/override")
def set_override(license_id: int, body: OverrideIn, request: Request) -> dict[str, Any]:
    """A time-boxed emergency override of the limit behavior."""
    st = _st(request)
    with st.sessions() as s:
        lic = review.set_override(s, license_id, _actor(request), mode=body.mode,
                                  minutes=body.minutes, reason=body.reason, params=body.params)
        refresh(s, st.policies, st.policy_modes)
        return _brief(lic)


@router.delete("/{license_id}/override")
def clear_override(license_id: int, request: Request) -> dict[str, Any]:
    st = _st(request)
    with st.sessions() as s:
        lic = review.clear_override(s, license_id, _actor(request))
        refresh(s, st.policies, st.policy_modes)
        return _brief(lic)


class ReExtractIn(BaseModel):
    hint: str | None = Field(default=None, max_length=1000)


@router.post("/{license_id}/re-extract", status_code=201)
async def re_extract(license_id: int, request: Request, body: ReExtractIn | None = None
                     ) -> dict[str, Any]:
    """Run the extractor again on the stored source and create a *new* draft version."""
    st = _st(request)
    with st.sessions() as s:
        old = review.get_license(s, license_id)
        vendor = s.scalars(select(Vendor).where(Vendor.slug == old.vendor_slug)).first()
        base_url = old.policy["base_url"]
        criticality = old.policy.get("ops", {}).get("criticality", "standard")
        source_url, excerpt, slug = old.source_url, old.source_excerpt, old.vendor_slug
    del vendor
    text = excerpt if not body or not body.hint else f"{excerpt}\n\nREVIEWER NOTE: {body.hint}"
    new = await _compile(st, CompileIn(vendor_slug=slug, base_url=base_url, source_text=text,
                                       criticality=criticality), _actor(request),
                         parent_id=license_id)
    with st.sessions() as s:
        row = s.get(License, new.id)
        assert row is not None
        row.source_url = source_url
        s.commit()
        return review.review_view(s, row)
