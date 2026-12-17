"""The review workflow through the admin API: gating, immutability, audit and activation."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.db.models import AuditEntry, License, PolicyReview
from app.main import create_app
from tests.unit.test_extractor import SOURCE, ScriptedLLM, good_llm_output

ALWAYS = ["billing.hard_cap", "legal_invariants.allow_ai_forwarding",
          "legal_invariants.allowed_environments", "legal_invariants.max_cache_ttl_seconds",
          "legal_invariants.pii_allowed"]


def make_client(settings: Settings, llm: ScriptedLLM) -> Iterator[TestClient]:
    with TestClient(create_app(settings, llm_factory=lambda: llm)) as c:
        yield c


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    yield from make_client(settings, ScriptedLLM(good_llm_output()))


@pytest.fixture
def compile_draft(admin: dict[str, str]) -> Callable[..., dict[str, Any]]:
    def _compile(client: TestClient, slug: str = "resend", actor: str = "alice",
                 **kw: Any) -> dict[str, Any]:
        body = {"vendor_slug": slug, "base_url": "https://api.resend.com",
                "source_text": SOURCE, "criticality": "critical", **kw}
        r = client.post("/api/licenses/compile", json=body, headers={**admin, "x-lg-actor": actor})
        assert r.status_code == 201, r.text
        return r.json()
    return _compile


def act(client: TestClient, admin: dict[str, str], path: str, actor: str = "alice",
        **json: Any) -> Any:
    return client.post(path, json=json or None, headers={**admin, "x-lg-actor": actor})


def make_ready(client: TestClient, admin: dict[str, str], lic: dict[str, Any],
               actor: str = "alice") -> int:
    lid = lic["id"]
    act(client, admin, f"/api/licenses/{lid}/confirm", actor, fields=ALWAYS)
    assert act(client, admin, f"/api/licenses/{lid}/submit", actor).status_code == 200
    return int(lid)


def test_compile_creates_draft_with_citations_and_flags(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    view = compile_draft(api)
    assert view["status"] == "draft" and view["vendor"] == "resend" and view["version"] == 1
    assert view["valid"] is True
    assert view["fields"]["billing.daily_quota"]["quote"].startswith("Free accounts can send")
    assert view["low_confidence_unconfirmed"] == ALWAYS
    assert view["policy"]["on_limit"]["mode"] == "defer"


def test_compile_input_rules(api, admin) -> None:  # type: ignore[no-untyped-def]
    base = {"vendor_slug": "x", "base_url": "https://x.example.com"}
    r = api.post("/api/licenses/compile", json=base, headers=admin)
    assert r.json()["error"]["code"] == "LG_SOURCE_INPUT"
    r = api.post("/api/licenses/compile", headers=admin,
                 json={**base, "source_text": SOURCE, "source_url": "https://a.example.com"})
    assert r.json()["error"]["code"] == "LG_SOURCE_INPUT"
    r = api.post("/api/licenses/compile", headers=admin,
                 json={**base, "source_url": "http://insecure.example.com/terms"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "LG_FETCH_SCHEME"
    r = api.post("/api/licenses/compile", headers=admin,
                 json={**base, "source_url": "https://169.254.169.254/latest"})
    assert r.json()["error"]["code"] == "LG_FETCH_BLOCKED"


def test_admin_token_required(api) -> None:  # type: ignore[no-untyped-def]
    assert api.get("/api/licenses/drafts").status_code == 401
    assert api.post("/api/licenses/compile", json={}).status_code == 401


def test_cannot_approve_before_confirming_low_confidence(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = compile_draft(api)["id"]
    act(api, admin, f"/api/licenses/{lid}/submit")
    r = act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    assert r.status_code == 422 and r.json()["error"]["code"] == "LG_APPROVAL_BLOCKED"
    assert r.json()["error"]["unconfirmed"] == ALWAYS


def test_cannot_approve_draft_that_was_never_submitted(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = compile_draft(api)["id"]
    act(api, admin, f"/api/licenses/{lid}/confirm", fields=ALWAYS)
    r = act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    assert r.status_code == 409 and r.json()["error"]["code"] == "LG_STATE_INVALID"


def test_validator_errors_block_approval(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lic = compile_draft(api)
    lid = lic["id"]
    # human widens caching beyond nothing then adds a rule that contradicts the new limit
    r = api.patch(f"/api/licenses/{lid}", headers=admin, json={"changes": {
        "legal_invariants.max_cache_ttl_seconds": 0,
        "enforcement_rules": [{"when": "quota_pct >= 80", "action": "enable_cache",
                               "params": {"ttl_seconds": 60}}]}})
    assert r.status_code == 200 and any(i["code"] == "LG-E101" for i in r.json()["issues"])
    act(api, admin, f"/api/licenses/{lid}/confirm", fields=ALWAYS[:0] + [
        f for f in api.get(f"/api/licenses/{lid}/review", headers=admin).json()[
            "low_confidence_unconfirmed"]])
    act(api, admin, f"/api/licenses/{lid}/submit")
    r = act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    assert r.status_code == 422
    assert any(i["code"] == "LG-E101" for i in r.json()["error"]["issues"])


def test_edit_that_breaks_schema_is_rejected_and_not_saved(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = compile_draft(api)["id"]
    before = api.get(f"/api/licenses/{lid}/review", headers=admin).json()["policy"]
    r = api.patch(f"/api/licenses/{lid}", headers=admin,
                  json={"changes": {"billing.meter": "carrier-pigeons"}})
    assert r.status_code == 422 and r.json()["error"]["code"] == "LG_EDIT_REJECTED"
    after = api.get(f"/api/licenses/{lid}/review", headers=admin).json()["policy"]
    assert after == before


def test_edit_records_original_and_counts_as_confirmation(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = compile_draft(api)["id"]
    r = api.patch(f"/api/licenses/{lid}", headers={**admin, "x-lg-actor": "alice"},
                  json={"changes": {"legal_invariants.max_cache_ttl_seconds": 3600,
                                    "legal_invariants.allowed_environments": ["prod", "dev"]}})
    assert r.status_code == 200
    view = r.json()
    assert view["policy"]["legal_invariants"]["max_cache_ttl_seconds"] == 3600
    assert view["fields"]["legal_invariants.max_cache_ttl_seconds"]["source"] == "human"
    assert "legal_invariants.max_cache_ttl_seconds" not in view["low_confidence_unconfirmed"]
    with api.app.state.lg.sessions() as s:
        rec = s.scalars(select(PolicyReview).where(PolicyReview.decision == "edited")).one()
        edit = rec.field_edits["legal_invariants.max_cache_ttl_seconds"]
        assert edit["llm_original"] == 86400 and edit["after"] == 3600


def test_happy_path_approve_and_activate(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = make_ready(api, admin, compile_draft(api), "alice")
    r = act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    assert r.status_code == 200 and r.json()["status"] == "approved"
    assert api.app.state.lg.policies == {}  # approved is not active: the proxy still has nothing
    r = act(api, admin, f"/api/licenses/{lid}/activate", "bob", mode="observe")
    assert r.status_code == 200 and r.json()["status"] == "active"
    pol = api.app.state.lg.policies["resend"]
    assert pol.billing.daily_quota == 100 and pol.ops.criticality == "critical"
    assert api.get("/api/licenses/active", headers=admin).json()[0]["activation_mode"] == "observe"
    assert act(api, admin, f"/api/licenses/{lid}/mode", "bob", mode="enforce").status_code == 200
    assert api.get("/api/licenses/active", headers=admin).json()[0]["activation_mode"] == "enforce"


def test_four_eyes_blocks_self_approval(settings: Settings, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    settings.four_eyes = True
    for client in make_client(settings, ScriptedLLM(good_llm_output())):
        lid = make_ready(client, admin, compile_draft(client, actor="alice"), "alice")
        r = act(client, admin, f"/api/licenses/{lid}/approve", "alice")
        assert r.status_code == 403 and r.json()["error"]["code"] == "LG_FOUR_EYES"
        assert act(client, admin, f"/api/licenses/{lid}/approve", "bob").status_code == 200


def test_warnings_must_be_acknowledged(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lic = compile_draft(api)
    lid = lic["id"]
    api.patch(f"/api/licenses/{lid}", headers=admin,
              json={"changes": {"on_limit.mode": "block"}})  # critical + block -> LG-W203
    make_ready(api, admin, {"id": lid})
    r = act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    assert r.status_code == 422 and r.json()["error"]["unacknowledged_warnings"] == [
        "LG-W203@on_limit.mode"]
    r = act(api, admin, f"/api/licenses/{lid}/approve", "bob",
            acknowledge_warnings=["LG-W203@on_limit.mode"])
    assert r.status_code == 200


def test_reject_needs_reason_and_never_reaches_proxy(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = make_ready(api, admin, compile_draft(api))
    assert act(api, admin, f"/api/licenses/{lid}/reject", "bob").status_code == 422
    r = act(api, admin, f"/api/licenses/{lid}/reject", "bob", reason="terms misread")
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    assert act(api, admin, f"/api/licenses/{lid}/activate", "bob").status_code == 409
    assert api.app.state.lg.policies == {}
    with api.app.state.lg.sessions() as s:
        assert s.get(License, lid).compiled_policy_json is None  # type: ignore[union-attr]


def test_request_changes_returns_to_editing(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = make_ready(api, admin, compile_draft(api))
    assert act(api, admin, f"/api/licenses/{lid}/request-changes", "bob").status_code == 422
    r = act(api, admin, f"/api/licenses/{lid}/request-changes", "bob", reason="re-check section 4")
    assert r.json()["status"] == "changes_requested"
    assert api.patch(f"/api/licenses/{lid}", headers=admin,
                     json={"changes": {"limits.requests_per_minute": 60}}).status_code == 200
    assert act(api, admin, f"/api/licenses/{lid}/submit").json()["status"] == "in_review"


def test_approved_versions_are_immutable(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = make_ready(api, admin, compile_draft(api))
    act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    r = api.patch(f"/api/licenses/{lid}", headers=admin,
                  json={"changes": {"limits.requests_per_minute": 1}})
    assert r.status_code == 409 and r.json()["error"]["code"] == "LG_IMMUTABLE"
    with api.app.state.lg.sessions() as s:  # tampering after approval is caught at activation
        row = s.get(License, lid)
        assert row is not None
        row.policy = {**row.policy, "limits": {"requests_per_minute": 99999}}
        s.commit()
    r = act(api, admin, f"/api/licenses/{lid}/activate", "bob", mode="enforce")
    assert r.status_code == 409 and r.json()["error"]["code"] == "LG_TAMPERED"


def test_new_version_supersedes_active_and_diff_shows_change(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    first = make_ready(api, admin, compile_draft(api))
    act(api, admin, f"/api/licenses/{first}/approve", "bob")
    act(api, admin, f"/api/licenses/{first}/activate", "bob", mode="enforce")
    second_view = compile_draft(api)
    second = second_view["id"]
    assert second_view["version"] == 2
    api.patch(f"/api/licenses/{second}", headers=admin,
              json={"changes": {"limits.requests_per_minute": 30}})
    review = api.get(f"/api/licenses/{second}/review", headers=admin).json()
    assert {"path": "limits.requests_per_minute", "active": None, "draft": 30} in \
        review["diff_against_active"]
    make_ready(api, admin, {"id": second})
    act(api, admin, f"/api/licenses/{second}/approve", "bob")
    act(api, admin, f"/api/licenses/{second}/activate", "bob", mode="enforce")
    active = api.get("/api/licenses/active", headers=admin).json()
    assert [a["id"] for a in active] == [second]
    assert api.app.state.lg.policies["resend"].limits.requests_per_minute == 30
    with api.app.state.lg.sessions() as s:
        assert s.get(License, first).status == "superseded"  # type: ignore[union-attr]


def test_failover_target_must_be_an_active_policy(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = compile_draft(api)["id"]
    api.patch(f"/api/licenses/{lid}", headers=admin, json={"changes": {
        "enforcement_rules": [{"when": "quota_pct >= 95", "action": "failover",
                               "params": {"target_vendor": "ghost"}}]}})
    make_ready(api, admin, {"id": lid})
    r = act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    assert r.status_code == 422
    assert any(i["code"] == "LG-E102" for i in r.json()["error"]["issues"])


def test_re_extract_makes_new_draft_and_keeps_old(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    old = compile_draft(api)["id"]
    r = act(api, admin, f"/api/licenses/{old}/re-extract", hint="check the cache limit")
    assert r.status_code == 201
    new = r.json()
    assert new["id"] != old and new["parent_id"] == old and new["version"] == 2
    assert api.get(f"/api/licenses/{old}/review", headers=admin).json()["status"] == "draft"


def test_every_decision_is_recorded_and_chained(api, admin, compile_draft) -> None:  # type: ignore[no-untyped-def]
    lid = make_ready(api, admin, compile_draft(api, actor="alice"), "alice")
    act(api, admin, f"/api/licenses/{lid}/approve", "bob")
    act(api, admin, f"/api/licenses/{lid}/activate", "bob", mode="enforce")
    history = api.get(f"/api/licenses/{lid}/review", headers=admin).json()["history"]
    decisions = [(h["decision"], h["reviewer"]) for h in history]
    assert decisions == [("drafted", "alice"), ("confirmed", "alice"), ("submitted", "alice"),
                         ("approved", "bob"), ("activated", "bob")]
    with api.app.state.lg.sessions() as s:
        actions = [a.action for a in s.scalars(select(AuditEntry))]
    assert {"license.drafted", "license.approved", "license.activated"} <= set(actions)
    assert api.get("/api/audit/verify", headers=admin).json()["audit_log"]["ok"] is True


def test_validate_endpoint_dry_run(api, admin) -> None:  # type: ignore[no-untyped-def]
    bad = {"vendor": "x", "base_url": "http://x.example.com",
           "billing": {"meter": "requests", "monthly_quota": 5},
           "on_limit": {"mode": "degrade"}}
    r = api.post("/api/licenses/validate", json=bad, headers=admin)
    assert r.json()["valid"] is False
    assert any(i["code"] == "LG-E105" for i in r.json()["issues"])
    assert api.get("/api/licenses/drafts", headers=admin).json() == []  # nothing stored
