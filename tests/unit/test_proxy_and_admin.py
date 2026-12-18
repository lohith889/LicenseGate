"""Proxy and admin API behaviour, using the test-only EchoVendor double (no network)."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import AuditEntry, UsageEvent, Vendor, VirtualKey
from tests.doubles.vendor import EchoVendor

VENDOR_KEY = "vendor-real-key-1234567890"


def _setup(client, register, issue_key, **vendor):  # type: ignore[no-untyped-def]
    register(client, **{"slug": "geo", "base_url": "https://api.geo.example.com/v1", **vendor})
    return issue_key(client)["key"]


# ---------- authentication ----------

def test_missing_and_invalid_keys(client_with_double: TestClient, register) -> None:  # type: ignore[no-untyped-def]
    register(client_with_double, slug="geo", base_url="https://api.geo.example.com")
    r = client_with_double.get("/proxy/geo/x")
    assert r.status_code == 401 and r.json()["error"]["code"] == "LG_KEY_MISSING"
    r = client_with_double.get("/proxy/geo/x", headers={"x-lg-key": "lg_prod_x_" + "a" * 32})
    assert r.json()["error"]["code"] == "LG_KEY_INVALID"


def test_revoked_key_rejected(client_with_double, register, issue_key, admin) -> None:  # type: ignore[no-untyped-def]
    register(client_with_double, slug="geo", base_url="https://api.geo.example.com")
    issued = issue_key(client_with_double)
    ok = client_with_double.get("/proxy/geo/x", headers={"x-lg-key": issued["key"]})
    assert ok.status_code == 200
    client_with_double.post(f"/api/keys/{issued['id']}/revoke", headers=admin)
    r = client_with_double.get("/proxy/geo/x", headers={"x-lg-key": issued["key"]})
    assert r.status_code == 401 and r.json()["error"]["code"] == "LG_KEY_REVOKED"


def test_expired_key_rejected(client_with_double, register, issue_key) -> None:  # type: ignore[no-untyped-def]
    register(client_with_double, slug="geo", base_url="https://api.geo.example.com")
    past = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    key = issue_key(client_with_double, expires_at=past)["key"]
    r = client_with_double.get("/proxy/geo/x", headers={"x-lg-key": key})
    assert r.json()["error"]["code"] == "LG_KEY_EXPIRED"


def test_unknown_vendor(client_with_double, issue_key) -> None:  # type: ignore[no-untyped-def]
    invalid = client_with_double.get("/proxy/nope/x", headers={"x-lg-key": "fake"})
    assert invalid.status_code == 401 and invalid.json()["error"]["code"] == "LG_KEY_INVALID"
    key = issue_key(client_with_double)["key"]
    r = client_with_double.get("/proxy/nope/x", headers={"x-lg-key": key})
    assert r.status_code == 404 and r.json()["error"]["code"] == "LG_VENDOR_UNKNOWN"


# ---------- key injection and header hygiene ----------

def test_query_key_injected_and_client_value_replaced(  # type: ignore[no-untyped-def]
        client_with_double, register, issue_key, echo_vendor: EchoVendor) -> None:
    key = _setup(client_with_double, register, issue_key, auth_style="query",
                 auth_name="apiKey", api_key=VENDOR_KEY)
    r = client_with_double.get("/proxy/geo/places?text=pizza&apiKey=attacker",
                               headers={"x-lg-key": key, "authorization": "Bearer client",
                                        "cookie": "a=b", "accept": "application/json"})
    assert r.status_code == 200
    sent = echo_vendor.requests[-1]
    assert str(sent.url).startswith("https://api.geo.example.com/v1/places?")
    assert sent.url.params.get_list("apiKey") == [VENDOR_KEY]
    assert sent.url.params["text"] == "pizza"
    lowered = {k.lower() for k in sent.headers}
    assert "x-lg-key" not in lowered and "cookie" not in lowered
    assert "authorization" not in lowered
    assert sent.headers["accept"] == "application/json"


def test_header_and_bearer_injection(client_with_double, register, issue_key, echo_vendor) -> None:  # type: ignore[no-untyped-def]
    register(client_with_double, slug="h", base_url="https://h.example.com", auth_style="header",
             auth_name="X-Api-Key", api_key=VENDOR_KEY)
    register(client_with_double, slug="b", base_url="https://b.example.com", auth_style="bearer",
             api_key=VENDOR_KEY)
    key = issue_key(client_with_double)["key"]
    client_with_double.get("/proxy/h/x", headers={"x-lg-key": key})
    assert echo_vendor.requests[-1].headers["x-api-key"] == VENDOR_KEY
    client_with_double.get("/proxy/b/x", headers={"x-lg-key": key})
    assert echo_vendor.requests[-1].headers["authorization"] == f"Bearer {VENDOR_KEY}"


@pytest.mark.parametrize("path", ["../admin", "a/../../x", "%2e%2e/secret", "a\\b",
                                  "https:%2F%2Fevil.example.com/x"])
def test_path_escape_rejected(client_with_double, register, issue_key, path: str) -> None:  # type: ignore[no-untyped-def]
    key = _setup(client_with_double, register, issue_key)
    r = client_with_double.get(f"/proxy/geo/{path}", headers={"x-lg-key": key})
    assert r.status_code in (400, 404)
    if r.status_code == 400:
        assert r.json()["error"]["code"] == "LG_PATH_REJECTED"


def test_response_headers_filtered(settings, issue_key, register) -> None:  # type: ignore[no-untyped-def]
    vendor = EchoVendor(extra_headers={"set-cookie": "s=1", "x-ratelimit-remaining": "41",
                                       "sunset": "Sat, 01 Jan 2028 00:00:00 GMT",
                                       "server": "nginx"})
    from app.main import create_app
    from tests.conftest import double_factory
    with TestClient(create_app(settings, client_factory=double_factory(vendor))) as c:
        key = _setup(c, register, issue_key)
        r = c.get("/proxy/geo/x", headers={"x-lg-key": key})
    assert r.headers["x-ratelimit-remaining"] == "41"
    assert "sunset" in r.headers and "x-lg-request-id" in r.headers
    assert "set-cookie" not in r.headers and "server" not in r.headers


def test_request_body_limit(settings, register, issue_key, echo_vendor) -> None:  # type: ignore[no-untyped-def]
    from app.main import create_app
    from tests.conftest import double_factory
    settings.max_request_body_bytes = 10
    with TestClient(create_app(settings, client_factory=double_factory(echo_vendor))) as c:
        key = _setup(c, register, issue_key)
        r = c.post("/proxy/geo/x", content=b"x" * 50, headers={"x-lg-key": key})
    assert r.status_code == 413 and r.json()["error"]["code"] == "LG_BODY_TOO_LARGE"
    assert echo_vendor.requests == []


# ---------- attribution, audit and redaction ----------

def test_usage_is_attributed_and_chained(client_with_double, register, issue_key, admin) -> None:  # type: ignore[no-untyped-def]
    key = _setup(client_with_double, register, issue_key, auth_style="query", auth_name="apiKey",
                 api_key=VENDOR_KEY)
    client_with_double.get("/proxy/geo/places?text=a", headers={"x-lg-key": key})
    client_with_double.get("/proxy/geo/places", headers={"x-lg-key": "lg_prod_bad_" + "z" * 32})
    usage = client_with_double.get("/api/usage", headers=admin).json()
    ok = next(u for u in usage if u["outcome"] == "forwarded")
    assert (ok["team"], ok["service"], ok["env"]) == ("product", "web-bff", "prod")
    assert ok["endpoint"] == "/places"  # query (which carries the vendor key) is not stored
    assert any(u["outcome"] == "LG_KEY_INVALID" for u in usage)
    chains = client_with_double.get("/api/audit/verify", headers=admin).json()
    assert chains["usage_events"]["ok"] and chains["usage_events"]["rows"] == 2
    assert chains["audit_log"]["ok"] and chains["audit_log"]["rows"] >= 2


def test_no_raw_secret_anywhere(client_with_double, register, issue_key, admin, settings,  # type: ignore[no-untyped-def]
                                caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    key = _setup(client_with_double, register, issue_key, auth_style="query", auth_name="apiKey",
                 api_key=VENDOR_KEY)
    client_with_double.get(f"/proxy/geo/{key}?x={VENDOR_KEY}", headers={"x-lg-key": key})
    logging.getLogger("licensegate.test").warning("leak attempt %s %s", key, VENDOR_KEY)

    api_text = "".join(client_with_double.get(p, headers=admin).text for p in (
        "/api/vendors", "/api/keys", "/api/usage", "/api/findings"))
    st = client_with_double.app.state.lg
    with st.sessions() as s:
        db_text = json.dumps([
            [str(getattr(r, c.name)) for c in r.__table__.columns]
            for model in (Vendor, VirtualKey, UsageEvent, AuditEntry)
            for r in s.scalars(select(model))
        ])
    for blob in (api_text, db_text, caplog.text):
        assert VENDOR_KEY not in blob
        assert key not in blob


def test_admin_requires_token(client_with_double) -> None:  # type: ignore[no-untyped-def]
    assert client_with_double.get("/api/vendors").status_code == 401
    r = client_with_double.get("/api/vendors", headers={"authorization": "Bearer wrong"})
    assert r.status_code == 401 and r.json()["error"]["code"] == "LG_ADMIN_UNAUTHORIZED"


def test_vendor_output_never_has_key_and_key_shown_once(  # type: ignore[no-untyped-def]
        client_with_double, register, issue_key, admin) -> None:
    out = register(client_with_double, slug="geo", base_url="https://a.example.com",
                   auth_style="query", auth_name="apiKey", api_key=VENDOR_KEY)
    assert out["has_key"] is True and VENDOR_KEY not in json.dumps(out)
    issued = issue_key(client_with_double)
    assert issued["key"].startswith("lg_prod_web-bff_")
    listed = client_with_double.get("/api/keys", headers=admin).json()
    assert all("key" not in k for k in listed)


def test_http_vendor_rejected_via_api(client_with_double, admin) -> None:  # type: ignore[no-untyped-def]
    r = client_with_double.post("/api/vendors", headers=admin,
                                json={"slug": "plain", "base_url": "http://example.com"})
    assert r.status_code == 422 and r.json()["error"]["code"] == "LG-E105"


def test_validation_error_does_not_echo_input(client_with_double, admin) -> None:  # type: ignore[no-untyped-def]
    r = client_with_double.post("/api/vendors", headers=admin,
                                json={"slug": "BAD SLUG", "base_url": "https://a.example.com",
                                      "api_key": VENDOR_KEY})
    assert r.status_code == 422 and VENDOR_KEY not in r.text
