"""Active policies: the only policies the proxy may use.

A policy is active only after a human approved it and an operator activated it. Drafts are never
loaded here. ``refresh`` rebuilds the in-process lookup; Phase 3 adds Redis pub/sub so other
workers refresh too.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.compiler.schema import LicensePolicy
from app.db.models import License


def active_policies(session: Session) -> dict[str, LicensePolicy]:
    out: dict[str, LicensePolicy] = {}
    rows = session.scalars(select(License).where(License.status == "active"))
    for lic in rows:
        compiled = lic.compiled_policy_json
        if compiled is not None:
            out[lic.vendor_slug] = LicensePolicy.model_validate(compiled)
    return out


def refresh(session: Session, target: dict[str, LicensePolicy]) -> None:
    fresh = active_policies(session)
    target.clear()
    target.update(fresh)
