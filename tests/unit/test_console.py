import secrets

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings


def test_console(client_with_double: TestClient, settings: Settings) -> None:
    c = client_with_double
    c.headers["x-lg-console"] = "1"
    base = "https://console.lg.localhost/api/console/"
    key = secrets.token_urlsafe()
    c.app.state.lg.settings.viewer_token = SecretStr(key)
    assert c.get(base + "overview").status_code == 401
    assert c.post("/api/console/login", json={"token": key}).status_code == 403
    assert c.post(base + "login", json={"token": key}).json() == {"role": "viewer"}
    assert c.get(base + "overview").json()["forecasts"] == []
    assert c.get(base + "audit").status_code == 403
    assert c.post(base + "logout").status_code == 200
    assert c.get(base + "overview").status_code == 401
    c.post(base + "login", json={"token": settings.admin_token.get_secret_value()})
    assert c.get(base + "audit").json()["audit_log"]["ok"]


def test_feed_keys_and_revoke(client_with_double, settings, register, issue_key) -> None:  # type: ignore[no-untyped-def]
    c = client_with_double
    register(c, slug="geo", base_url="https://api.geo.example.com")
    issued = issue_key(c)
    raw = issued["key"]
    for _ in range(3):
        assert c.get("/proxy/geo/x", headers={"x-lg-key": raw}).status_code == 200
    viewer, reviewer = secrets.token_urlsafe(), secrets.token_urlsafe()
    c.app.state.lg.settings.viewer_token = SecretStr(viewer)
    c.app.state.lg.settings.reviewer_token = SecretStr(reviewer)
    c.headers["x-lg-console"] = "1"
    base = "https://console.lg.localhost/api/console/"

    c.post(base + "login", json={"token": viewer})
    assert c.get(base + "keys").status_code == 403
    assert c.post(base + f"keys/{issued['id']}/revoke").status_code == 403
    events = c.get(base + "feed").json()["events"]
    assert len(events) == 3 and events[0]["vendor"] == "geo"
    assert all("key_id" not in event and "key_tag" not in event for event in events)
    # feed rows are exactly the usage_events rows
    stored = {e["id"]: e for e in c.get("/api/usage", headers={
        "authorization": f"Bearer {settings.admin_token.get_secret_value()}"}).json()}
    for e in events:
        row = stored[e["id"]]
        assert all(e[k] == row[k] for k in ("request_id", "service", "status_code", "outcome"))
    assert c.get(base + f"feed?after={events[-1]['id']}").json()["events"] == []

    c.post(base + "logout")
    c.post(base + "login", json={"token": reviewer})
    assert c.get(base + "keys").status_code == 200
    feed = c.get(base + "feed")
    assert {event["key_id"] for event in feed.json()["events"]} == {issued["id"]}
    assert raw not in feed.text
    tags = {event["key_tag"] for event in feed.json()["events"]}
    assert len(tags) == 1 and len(tags.pop()) == 8
    assert c.post(base + f"keys/{issued['id']}/revoke").status_code == 403

    c.post(base + "logout")
    c.post(base + "login", json={"token": settings.admin_token.get_secret_value()})
    assert c.post(base + f"keys/{issued['id']}/revoke").json()["is_active"] is False
    r = c.get("/proxy/geo/x", headers={"x-lg-key": raw})
    assert r.status_code == 401 and r.json()["error"]["code"] == "LG_KEY_REVOKED"
    after = c.get(base + "feed").json()["events"]
    assert after[-1]["outcome"] == "LG_KEY_REVOKED"
    everything = c.get(base + "feed").text + c.get(base + "keys").text
    assert raw not in everything and "key_hash" not in everything


# ---------- Phase 5 slice 3: review, operator controls, keys, sessions ----------
from types import SimpleNamespace  # noqa: E402
from typing import Any  # noqa: E402

import pytest  # noqa: E402
from sqlalchemy import select  # noqa: E402

from app.db.models import AuditEntry, License  # noqa: E402
from tests.unit.test_enforcement_proxy import policy_doc  # noqa: E402

BASE_URL = "https://console.lg.localhost/api/console/"


@pytest.fixture
def console(client_with_double: TestClient, settings: Settings) -> Any:
    c = client_with_double
    tokens = {"viewer": secrets.token_urlsafe(), "reviewer": secrets.token_urlsafe(),
              "admin": settings.admin_token.get_secret_value()}
    c.app.state.lg.settings.viewer_token = SecretStr(tokens["viewer"])
    c.app.state.lg.settings.reviewer_token = SecretStr(tokens["reviewer"])
    c.headers["x-lg-console"] = "1"

    def sign_in(role: str, name: str = "") -> None:
        c.post(BASE_URL + "logout")
        r = c.post(BASE_URL + "login", json={"token": tokens[role], "name": name})
        assert r.status_code == 200, r.text
    return SimpleNamespace(c=c, sign_in=sign_in, tokens=tokens)


def _draft(client: TestClient, doc: dict[str, Any]) -> int:
    with client.app.state.lg.sessions() as s:  # type: ignore[attr-defined]
        row = License(
            vendor_slug=doc["vendor"], version=1, status="draft", archetype="hard_quota",
            policy=doc, field_meta={}, confirmed_fields=[], acknowledged_warnings=[],
            validator_snapshot=[], source_sha256="0" * 64, source_excerpt="",
            created_by="seed", created_at="2026-12-18T00:00:00+00:00",
            updated_at="2026-12-18T00:00:00+00:00")
        s.add(row)
        s.commit()
        return int(row.id)


def test_review_and_operator_controls_by_role(console: Any, lg: Any) -> None:
    c = console.c
    lg.vendor("geo")
    lid = _draft(c, policy_doc("geo"))
    console.sign_in("viewer")
    assert c.get(BASE_URL + "licenses/drafts").status_code == 403
    assert c.get(BASE_URL + "licenses/active").status_code == 200

    console.sign_in("reviewer", "alice")
    assert [d["id"] for d in c.get(BASE_URL + "licenses/drafts").json()] == [lid]
    assert c.get(BASE_URL + f"licenses/{lid}/review").json()["issues"] is not None
    assert c.post(BASE_URL + f"licenses/{lid}/submit").status_code == 200
    view = c.get(BASE_URL + f"licenses/{lid}/review").json()
    ack = [f"{i['code']}@{i['path']}" for i in view["issues"] if i["severity"] == "warning"]
    assert c.post(BASE_URL + f"licenses/{lid}/approve",
                  json={"acknowledge_warnings": ack}).status_code == 200
    # a reviewer cannot take a policy live or change the limit behavior
    assert c.post(BASE_URL + f"licenses/{lid}/activate", json={"mode": "enforce"}).status_code == 403
    assert c.post(BASE_URL + f"licenses/{lid}/limit-behavior",
                  json={"mode": "alert", "reason": "x"}).status_code == 403

    console.sign_in("admin", "carol")
    assert c.post(BASE_URL + f"licenses/{lid}/activate", json={"mode": "enforce"}).status_code == 200
    key = lg.key()
    for _ in range(10):
        assert lg.call(key).status_code == 200
    assert lg.call(key).status_code == 403  # block at the limit (LICENSE_QUOTA_EXCEEDED)
    r = c.post(BASE_URL + f"licenses/{lid}/limit-behavior", json={
        "mode": "allow_overage", "reason": "launch week", "overage_cap_pct": 20})
    assert r.status_code == 200, r.text
    assert lg.call(key).status_code == 200  # the operator's change applies to the next request
    assert c.get(BASE_URL + "meters/geo").json()["daily_used"] == 11
    # the audit trail names the console user
    with c.app.state.lg.sessions() as s:
        actors = {e.actor for e in s.scalars(select(AuditEntry))}
    assert {"reviewer:alice", "admin:carol"} <= actors


def test_key_issue_rotate_and_findings_roles(console: Any, lg: Any) -> None:
    c = console.c
    lg.vendor("geo")
    console.sign_in("reviewer")
    body = {"team": "t", "service": "svc", "env": "prod"}
    assert c.post(BASE_URL + "keys", json=body).status_code == 403
    assert c.get(BASE_URL + "api-bom").status_code == 200
    assert c.get(BASE_URL + "findings").status_code == 200
    console.sign_in("viewer")
    assert c.get(BASE_URL + "api-bom").status_code == 403
    assert c.patch(BASE_URL + "findings/1", json={"status": "open", "reason": "recheck"}
                   ).status_code == 403

    console.sign_in("admin")
    old = c.post(BASE_URL + "keys", json=body).json()
    new = c.post(BASE_URL + f"keys/{old['id']}/rotate").json()
    assert new["replaced_key_id"] == old["id"] and new["key"] != old["key"]
    assert lg.call(old["key"]).json()["error"]["code"] == "LG_KEY_REVOKED"
    assert lg.call(new["key"]).status_code == 200
    listing = c.get(BASE_URL + "keys").text
    assert old["key"] not in listing and new["key"] not in listing


def test_session_expiry_and_login_lockout(console: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    import time as real_time
    clock = [real_time.time()]
    monkeypatch.setattr("app.api.console.time", SimpleNamespace(time=lambda: clock[0]))
    c = console.c
    console.sign_in("viewer")
    assert c.get(BASE_URL + "overview").status_code == 200
    clock[0] += 1799
    assert c.get(BASE_URL + "overview").status_code == 200
    clock[0] += 2
    assert c.get(BASE_URL + "overview").status_code == 401

    for _ in range(5):
        assert c.post(BASE_URL + "login", json={"token": "wrong"}).status_code == 401
    # locked out, even with a correct token
    assert c.post(BASE_URL + "login", json={"token": console.tokens["viewer"]}).status_code == 429
    clock[0] += 301
    assert c.post(BASE_URL + "login", json={"token": console.tokens["viewer"]}).status_code == 200


def test_what_if_replay_impact_and_stored_sessions(console: Any, lg: Any) -> None:
    c = console.c
    lg.vendor("geo")
    key = lg.key()
    for _ in range(12):
        assert lg.call(key).status_code == 200  # no policy yet: everything passes
    lid = _draft(c, policy_doc("geo", billing={"meter": "requests", "daily_quota": 5,
                                               "hard_cap": True}))
    console.sign_in("viewer")
    assert c.get(BASE_URL + f"licenses/{lid}/what-if").status_code == 403
    imp = c.get(BASE_URL + "impact/geo").json()
    assert imp["requests"] == 12 and imp["refused"] == 0 and imp["served"] == 12
    console.sign_in("reviewer")
    r = c.get(BASE_URL + f"licenses/{lid}/what-if").json()
    assert r["requests"] == 12 and r["would_allow"] == 5 and r["would_refuse"] == 7
    assert r["actually_refused"] == 0 and r["decisions_that_change"] == 7
    assert r["refused_by_service"] == {"web-bff": 7}
    assert "cache hits" in r["not_simulated"]
    # the replay does not touch the live meter
    before = c.get(BASE_URL + "meters/geo").json()["daily_used"]
    c.get(BASE_URL + f"licenses/{lid}/what-if")
    assert c.get(BASE_URL + "meters/geo").json()["daily_used"] == before
    # only a hash of the session cookie is stored
    cookie = next(v for k, v in c.cookies.items() if k.endswith("lg-console"))
    with c.app.state.lg.sessions() as s:
        from app.db.models import ConsoleSession
        stored = [row.sid_hash for row in s.scalars(select(ConsoleSession))]
    assert stored and cookie not in stored
