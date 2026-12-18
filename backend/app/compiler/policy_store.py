"""Active policies: the only policies the proxy may use.

A policy is active only after a human approved it and an operator activated it. Drafts are never
loaded here. ``refresh`` rebuilds the in-process lookup (policy and activation mode); a Redis
pub/sub refresh for several workers is not built yet (this process is the only worker).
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


def active_modes(session: Session) -> dict[str, str]:
    rows = session.scalars(select(License).where(License.status == "active"))
    return {lic.vendor_slug: lic.activation_mode or "observe" for lic in rows}


def refresh(session: Session, target: dict[str, LicensePolicy],
            modes: dict[str, str] | None = None) -> None:
    fresh = active_policies(session)
    fresh_modes = active_modes(session)
    target.clear()
    target.update(fresh)
    if modes is not None:
        modes.clear()
        modes.update(fresh_modes)
