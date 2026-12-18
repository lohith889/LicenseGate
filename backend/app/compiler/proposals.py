"""Review a bounded policy change against local, approved state."""
import argparse
import copy
import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.compiler import review
from app.compiler.extractor import Draft, FieldMeta
from app.compiler.schema import LicensePolicy
from app.db.models import License
from app.db.session import make_engine
from app.errors import LGError
from app.proxy.replay import recent

FIELD = "billing.internal_allowance"


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    vendor: str = Field(pattern=r"^[a-z0-9-]{1,64}$")
    base_version: int = Field(gt=0)
    daily: int = Field(gt=0, le=2**53 - 1)


class Packet(Proposal):
    requests: int = Field(ge=0, le=20000)
    would_refuse: int = Field(ge=0, le=20000)
    actually_refused: int = Field(ge=0, le=20000)
    decisions_that_change: int = Field(ge=0, le=20000)
    truncated: bool


def prepare(s: Session, change: Proposal) -> tuple[License, LicensePolicy]:
    base = s.scalars(select(License).where(
        License.vendor_slug == change.vendor, License.status == "active")).one_or_none()
    if (not base or base.version != change.base_version or not base.approved_by
            or base.version_hash != review.policy_hash(base.policy)):
        raise LGError(409, "LG_BASE_CHANGED", "check the approved active version")
    policy = LicensePolicy.model_validate(base.policy)
    billing = policy.billing
    allowance = billing.internal_allowance or {}
    if (billing.meter != "requests" or not billing.daily_quota
            or change.daily >= billing.daily_quota or change.daily == allowance.get("daily")):
        raise LGError(422, "LG_ALLOWANCE_INVALID", "choose a changed value below the daily quota")
    billing.internal_allowance = {**allowance, "daily": float(change.daily)}
    return base, policy


def preview(s: Session, change: Proposal) -> dict[str, Any]:
    base, policy = prepare(s, change)
    result = recent(s, policy, 24)
    before = base.policy["billing"].get("internal_allowance") or {}
    return {**change.model_dump(), "previous_daily": before.get("daily"), "hours": 24,
            **{key: result[key] for key in ("requests", "would_refuse", "actually_refused",
                                            "decisions_that_change", "not_simulated", "truncated")}}


def submit(s: Session, change: Proposal, actor: str) -> License:
    base, policy = prepare(s, change)
    meta = {key: FieldMeta(**value) for key, value in base.field_meta.items()}
    meta[FIELD] = FieldMeta(FIELD, "proposal", value=policy.billing.internal_allowance,
                            note="Policy proposal. Confirm the daily allowance.")
    doc = copy.deepcopy(base.policy)
    doc["billing"]["internal_allowance"] = policy.billing.internal_allowance
    draft = Draft(doc, base.archetype, meta)
    lic = review.create_draft(s, slug=base.vendor_slug, draft=draft, excerpt=base.source_excerpt,
                              source_url=base.source_url, source_sha256=base.source_sha256,
                              created_by=actor, parent_id=base.id)
    lic.confirmed_fields = [p for p in base.confirmed_fields if p != FIELD]
    return review.submit(s, lic.id, actor, reason=f"proposal:{base.version_hash}")


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="lg policy")
    parser.add_argument("command", choices=["diff"])
    parser.add_argument("proposal", type=Path)
    parser.add_argument("--pr", action="store_true", help="emit a PR review packet")
    parser.add_argument("--db", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        with args.proposal.open("rb") as stream:
            raw = stream.read(4097)
        if len(raw) > 4096:
            raise ValueError
        change = Proposal.model_validate_json(raw)
        path = args.db.resolve(strict=True).as_uri()
        engine = make_engine(f"sqlite:///{path}?mode=ro&uri=true")
        try:
            with Session(engine) as s:
                result = preview(s, change)
                if args.pr:
                    result = {key: result[key] for key in Packet.model_fields}
                    print(Packet.model_validate(result).model_dump_json())
                else:
                    print(json.dumps(result))
        finally:
            engine.dispose()
    except (OSError, ValueError, LGError, SQLAlchemyError):
        print("Policy preview failed. Check the file, database, active version and allowance.")
        return 2
    return 0
