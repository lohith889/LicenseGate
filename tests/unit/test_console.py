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
