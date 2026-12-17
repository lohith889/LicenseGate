"""The review workflow (PLAN.md 3.5): draft → in_review → approved → active, or rejected /
changes_requested. Every transition is a human decision recorded in ``policy_reviews`` and in the
hash-chained audit log. Approved and active versions are immutable.
"""

from __future__ import annotations

import copy
import hashlib
import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.audit.chain import append_audit
from app.compiler.extractor import Draft, FieldMeta, needs_confirmation
from app.compiler.policy_store import active_policies
from app.compiler.schema import LicensePolicy
from app.compiler.validator import Issue, has_errors, parse_policy, validate_policy
from app.db.models import License, PolicyReview
from app.db.session import utcnow_iso
from app.errors import LGError

EDITABLE = ("draft", "in_review", "changes_requested")


def _issues_payload(issues: list[Issue]) -> list[dict[str, str]]:
    return [i.as_dict() for i in issues]


def policy_hash(policy: dict[str, Any]) -> str:
    body = json.dumps(policy, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def warning_key(issue: dict[str, str]) -> str:
    return f"{issue['code']}@{issue['path']}"


def get_license(session: Session, license_id: int) -> License:
    lic = session.get(License, license_id)
    if lic is None:
        raise LGError(404, "LG_LICENSE_UNKNOWN", "no such license draft")
    return lic


def validate_license(session: Session, lic: License) -> list[Issue]:
    policy, issues = parse_policy(lic.policy)
    if policy is None:
        return issues
    others = {k: v for k, v in active_policies(session).items() if k != lic.vendor_slug}
    return validate_policy(policy, others)


def low_confidence_unconfirmed(lic: License) -> list[str]:
    return sorted(p for p, raw in lic.field_meta.items()
                  if needs_confirmation(p, raw) and p not in lic.confirmed_fields)


def _record(session: Session, lic: License, reviewer: str, decision: str, *,
            reason: str | None = None, edits: dict[str, Any] | None = None) -> None:
    session.add(PolicyReview(
        license_id=lic.id, decided_at=utcnow_iso(), reviewer=reviewer, decision=decision,
        reason=reason, field_edits=edits or {}, low_confidence_confirmed=list(lic.confirmed_fields),
        validator_snapshot=list(lic.validator_snapshot)))
    session.commit()
    append_audit(session, actor=reviewer, action=f"license.{decision}",
                 target=f"{lic.vendor_slug}@v{lic.version}",
                 details={"license_id": lic.id, "reason": reason, "status": lic.status})


def _touch(session: Session, lic: License) -> None:
    lic.updated_at = utcnow_iso()
    session.commit()


def create_draft(session: Session, *, slug: str, draft: Draft, excerpt: str,
                 source_url: str | None, source_sha256: str, created_by: str,
                 parent_id: int | None = None) -> License:
    latest = session.scalars(select(License.version).where(License.vendor_slug == slug)
                             .order_by(License.version.desc()).limit(1)).first()
    now = utcnow_iso()
    lic = License(
        vendor_slug=slug, version=(latest or 0) + 1, status="draft", archetype=draft.archetype,
        policy=draft.policy, field_meta={p: m.as_dict() for p, m in draft.field_meta.items()},
        confirmed_fields=[], acknowledged_warnings=[], validator_snapshot=[],
        source_url=source_url, source_sha256=source_sha256, source_excerpt=excerpt[:30_000],
        parent_id=parent_id, created_by=created_by, created_at=now, updated_at=now)
    session.add(lic)
    session.commit()
    lic.validator_snapshot = _issues_payload(validate_license(session, lic))
    _record(session, lic, created_by, "drafted")
    session.commit()
    return lic


def submit(session: Session, license_id: int, actor: str) -> License:
    lic = get_license(session, license_id)
    if lic.status not in ("draft", "changes_requested"):
        raise LGError(409, "LG_STATE_INVALID", f"cannot submit a license in state '{lic.status}'")
    lic.status = "in_review"
    _touch(session, lic)
    _record(session, lic, actor, "submitted")
    return lic


def _set_path(doc: Any, path: str, value: Any) -> Any:
    parts = path.split(".")
    node = doc
    for i, part in enumerate(parts):
        last = i == len(parts) - 1
        key: Any = int(part) if isinstance(node, list) else part
        if isinstance(node, list):
            if not 0 <= key < len(node):
                raise LGError(422, "LG_EDIT_PATH", f"no element '{part}' in '{path}'")
        elif not isinstance(node, dict):
            raise LGError(422, "LG_EDIT_PATH", f"'{path}' goes through a non-container value")
        if last:
            before = node[key] if (isinstance(node, list) or key in node) else None
            node[key] = value
            return before
        if isinstance(node, dict) and key not in node:
            node[key] = {}
        node = node[key]
    raise LGError(422, "LG_EDIT_PATH", "empty path")


def edit(session: Session, license_id: int, actor: str, changes: dict[str, Any]) -> License:
    lic = get_license(session, license_id)
    if lic.status not in EDITABLE:
        raise LGError(409, "LG_IMMUTABLE", f"a '{lic.status}' version cannot be edited; "
                      "create a new draft instead")
    if not changes:
        raise LGError(422, "LG_EDIT_EMPTY", "no changes given")
    working = copy.deepcopy(lic.policy)
    edits: dict[str, Any] = {}
    for path, value in changes.items():
        before = _set_path(working, path, value)
        original = lic.field_meta.get(path, {}).get("value", before)
        edits[path] = {"before": before, "after": value, "llm_original": original}
    policy, issues = parse_policy(working)
    if policy is None:
        raise LGError(422, "LG_EDIT_REJECTED", "the edit makes the policy invalid; nothing saved",
                      {"issues": _issues_payload(issues)})
    lic.policy = policy.model_dump(mode="json")
    meta = dict(lic.field_meta)
    for path, value in changes.items():
        prior = meta.get(path, {})
        meta[path] = FieldMeta(path, "human", value=value, quote=prior.get("quote", ""),
                               confidence=1.0, note="set by a reviewer").as_dict()
    lic.field_meta = meta
    lic.acknowledged_warnings = []  # a changed policy needs its warnings re-acknowledged
    lic.validator_snapshot = _issues_payload(validate_license(session, lic))
    _touch(session, lic)
    _record(session, lic, actor, "edited", edits=edits)
    return lic


def confirm(session: Session, license_id: int, actor: str, fields: list[str]) -> License:
    lic = get_license(session, license_id)
    if lic.status not in EDITABLE:
        raise LGError(409, "LG_IMMUTABLE", f"a '{lic.status}' version cannot be changed")
    pending = set(low_confidence_unconfirmed(lic))
    unknown = [f for f in fields if f not in pending and f not in lic.confirmed_fields]
    if unknown:
        raise LGError(422, "LG_CONFIRM_UNKNOWN", f"not low-confidence fields: {sorted(unknown)}")
    lic.confirmed_fields = sorted(set(lic.confirmed_fields) | set(fields))
    _touch(session, lic)
    _record(session, lic, actor, "confirmed")
    return lic


def approve(session: Session, license_id: int, actor: str, *, four_eyes: bool,
            acknowledge_warnings: list[str]) -> License:
    lic = get_license(session, license_id)
    if lic.status != "in_review":
        raise LGError(409, "LG_STATE_INVALID", f"cannot approve a license in state '{lic.status}'")
    if four_eyes and actor == lic.created_by:
        raise LGError(403, "LG_FOUR_EYES", "the person who created the draft cannot approve it")
    issues = _issues_payload(validate_license(session, lic))
    lic.validator_snapshot = issues
    errors = [i for i in issues if i["severity"] == "error"]
    if errors:
        raise LGError(422, "LG_APPROVAL_BLOCKED", "validator errors must be fixed first",
                      {"issues": errors})
    pending = low_confidence_unconfirmed(lic)
    if pending:
        raise LGError(422, "LG_APPROVAL_BLOCKED",
                      "low-confidence fields must be confirmed or edited first",
                      {"unconfirmed": pending})
    needed = {warning_key(i) for i in issues if i["severity"] == "warning"}
    missing = sorted(needed - set(acknowledge_warnings))
    if missing:
        raise LGError(422, "LG_APPROVAL_BLOCKED", "warnings must be acknowledged",
                      {"unacknowledged_warnings": missing})
    lic.acknowledged_warnings = sorted(needed)
    lic.status = "approved"
    lic.approved_by = actor
    lic.version_hash = policy_hash(lic.policy)
    lic.compiled_policy_json = copy.deepcopy(lic.policy)
    _touch(session, lic)
    _record(session, lic, actor, "approved")
    return lic


def _require_reason(reason: str | None) -> str:
    if not reason or not reason.strip():
        raise LGError(422, "LG_REASON_REQUIRED", "a reason is required")
    return reason.strip()[:2000]


def reject(session: Session, license_id: int, actor: str, reason: str | None) -> License:
    lic = get_license(session, license_id)
    if lic.status not in EDITABLE:
        raise LGError(409, "LG_STATE_INVALID", f"cannot reject a license in state '{lic.status}'")
    why = _require_reason(reason)
    lic.status = "rejected"
    lic.compiled_policy_json = None
    _touch(session, lic)
    _record(session, lic, actor, "rejected", reason=why)
    return lic


def request_changes(session: Session, license_id: int, actor: str, comments: str | None
                    ) -> License:
    lic = get_license(session, license_id)
    if lic.status != "in_review":
        raise LGError(409, "LG_STATE_INVALID",
                      f"cannot request changes in state '{lic.status}'")
    why = _require_reason(comments)
    lic.status = "changes_requested"
    _touch(session, lic)
    _record(session, lic, actor, "changes_requested", reason=why)
    return lic


def activate(session: Session, license_id: int, actor: str, mode: str) -> License:
    if mode not in ("observe", "enforce"):
        raise LGError(422, "LG_MODE_INVALID", "mode must be 'observe' or 'enforce'")
    lic = get_license(session, license_id)
    if lic.status != "approved":
        raise LGError(409, "LG_STATE_INVALID",
                      f"only an approved version can be activated (state is '{lic.status}')")
    if lic.version_hash != policy_hash(lic.policy):
        raise LGError(409, "LG_TAMPERED", "the approved policy changed after approval")
    issues = validate_license(session, lic)  # failover targets may have changed since approval
    if has_errors(issues):
        raise LGError(422, "LG_ACTIVATION_BLOCKED", "validation fails against current policies",
                      {"issues": _issues_payload([i for i in issues if i.severity == "error"])})
    for prior in session.scalars(select(License).where(License.vendor_slug == lic.vendor_slug,
                                                       License.status == "active")):
        prior.status = "superseded"
    lic.status = "active"
    lic.activation_mode = mode
    _touch(session, lic)
    _record(session, lic, actor, "activated", reason=f"mode={mode}")
    return lic


def set_mode(session: Session, license_id: int, actor: str, mode: str) -> License:
    """Switch an active policy between observe (log only) and enforce."""
    if mode not in ("observe", "enforce"):
        raise LGError(422, "LG_MODE_INVALID", "mode must be 'observe' or 'enforce'")
    lic = get_license(session, license_id)
    if lic.status != "active":
        raise LGError(409, "LG_STATE_INVALID", "only an active policy has a mode")
    lic.activation_mode = mode
    _touch(session, lic)
    _record(session, lic, actor, "mode_changed", reason=f"mode={mode}")
    return lic


def review_view(session: Session, lic: License) -> dict[str, Any]:
    policy = LicensePolicy.model_validate(lic.policy) if parse_policy(lic.policy)[0] else None
    return {
        "id": lic.id, "vendor": lic.vendor_slug, "version": lic.version, "status": lic.status,
        "archetype": lic.archetype, "policy": lic.policy, "valid": policy is not None,
        "fields": lic.field_meta, "low_confidence_unconfirmed": low_confidence_unconfirmed(lic),
        "confirmed_fields": lic.confirmed_fields,
        "issues": _issues_payload(validate_license(session, lic)),
        "source_url": lic.source_url, "source_sha256": lic.source_sha256,
        "created_by": lic.created_by, "approved_by": lic.approved_by,
        "version_hash": lic.version_hash, "activation_mode": lic.activation_mode,
        "parent_id": lic.parent_id,
    }


def diff_against_active(session: Session, lic: License) -> list[dict[str, Any]]:
    active = session.scalars(select(License).where(
        License.vendor_slug == lic.vendor_slug, License.status == "active")).first()
    if active is None:
        return []

    def flatten(node: Any, prefix: str = "") -> dict[str, Any]:
        if isinstance(node, dict):
            out: dict[str, Any] = {}
            for k, v in node.items():
                out.update(flatten(v, f"{prefix}{k}."))
            return out
        if isinstance(node, list):
            out = {}
            for i, v in enumerate(node):
                out.update(flatten(v, f"{prefix}{i}."))
            return out
        return {prefix.rstrip("."): node}

    old, new = flatten(active.policy), flatten(lic.policy)
    return [{"path": k, "active": old.get(k), "draft": new.get(k)}
            for k in sorted(set(old) | set(new)) if old.get(k) != new.get(k)]
