"""Retiring an active policy: reason required, history kept, proxy stops using it, audited."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.compiler.policy_store import active_policies
from app.config import Settings
from app.db.models import AuditEntry, PolicyReview
from app.main import create_app
from tests.conftest import double_factory, make_helpers
from tests.doubles.vendor import EchoVendor
from tests.unit.test_enforcement_proxy import policy_doc


def test_retire_requires_reason_and_keeps_history(
        client_with_double: TestClient, lg: Any, admin: dict[str, str]) -> None:
    lg.vendor("geo")
    lid = lg.activate(policy_doc("geo"), mode="observe")
    no_reason = client_with_double.post(f"/api/licenses/{lid}/retire", json={}, headers=admin)
    assert no_reason.status_code == 422 and no_reason.json()["error"]["code"] == "LG_REASON_REQUIRED"
    ok = client_with_double.post(f"/api/licenses/{lid}/retire",
                                 json={"reason": "vendor withdrawn"}, headers=admin)
    assert ok.status_code == 200 and ok.json()["status"] == "superseded"
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    with st.sessions() as s:
        assert "geo" not in active_policies(s)
        decisions = [r.decision for r in s.scalars(select(PolicyReview))]
        assert "retired" in decisions
        audit = [a.action for a in s.scalars(select(AuditEntry))]
        assert "license.retired" in audit


def test_retire_only_applies_to_active_versions(
        client_with_double: TestClient, lg: Any, admin: dict[str, str]) -> None:
    lg.vendor("geo")
    lid = lg.activate(policy_doc("geo"), mode="observe")
    client_with_double.post(f"/api/licenses/{lid}/retire", json={"reason": "x"}, headers=admin)
    again = client_with_double.post(f"/api/licenses/{lid}/retire",
                                    json={"reason": "x"}, headers=admin)
    assert again.status_code == 409 and again.json()["error"]["code"] == "LG_STATE_INVALID"


def test_retired_vendor_is_no_longer_served(
        settings: Settings, admin: dict[str, str], echo_vendor: EchoVendor) -> None:
    strict = settings.model_copy(update={"require_policy": True})
    with TestClient(create_app(strict, client_factory=double_factory(echo_vendor))) as client:
        lg = make_helpers(client, admin)
        lg.vendor("geo")
        lid = lg.activate(policy_doc("geo"), mode="observe")
        key = lg.key()
        assert lg.call(key, "/a").status_code == 200
        client.post(f"/api/licenses/{lid}/retire", json={"reason": "withdrawn"}, headers=admin)
        r = lg.call(key, "/b")
        assert r.status_code == 403 and r.json()["error"]["code"] == "LG_NO_POLICY"
        assert len(echo_vendor.requests) == 1  # the retired vendor got no second request
