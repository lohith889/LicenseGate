"""Sandbox keys: issued by the developer token only, capped, and never counted on vendor meters."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.config import Settings
from app.main import create_app
from tests.conftest import double_factory, make_helpers
from tests.doubles.vendor import EchoVendor
from tests.unit.test_enforcement_proxy import policy_doc

DEV = {"authorization": "Bearer dev-token-for-tests"}


def _client(settings: Settings, echo: EchoVendor, cap: int = 3) -> TestClient:
    s = settings.model_copy(update={"dev_token": SecretStr("dev-token-for-tests"),
                                    "sandbox_daily_requests": cap})
    return TestClient(create_app(s, client_factory=double_factory(echo)))


def test_dev_token_issues_only_sandbox_keys(
        settings: Settings, admin: dict[str, str], echo_vendor: EchoVendor) -> None:
    with _client(settings, echo_vendor) as c:
        assert c.post("/api/dev/sandbox-key", json={"team": "t", "service": "web"}).status_code == 401
        wrong = c.post("/api/dev/sandbox-key", json={"team": "t", "service": "web"},
                       headers={"authorization": "Bearer nope"})
        assert wrong.status_code == 401
        ok = c.post("/api/dev/sandbox-key", json={"team": "t", "service": "web"}, headers=DEV)
        assert ok.status_code == 201
        body = ok.json()
        assert body["env"] == "dev" and body["priority"] == "batch" and body["expires_at"]
        assert body["key"].startswith("lg_dev_web_")
        # the dev token is not an admin token
        assert c.get("/api/keys", headers=DEV).status_code == 401


def test_no_dev_token_configured_means_no_sandbox_issue(
        settings: Settings, echo_vendor: EchoVendor) -> None:
    with TestClient(create_app(settings, client_factory=double_factory(echo_vendor))) as c:
        r = c.post("/api/dev/sandbox-key", json={"team": "t", "service": "web"},
                   headers=DEV)
        assert r.status_code == 401


def test_sandbox_key_is_capped_and_does_not_use_the_vendor_meter(
        settings: Settings, admin: dict[str, str], echo_vendor: EchoVendor) -> None:
    with _client(settings, echo_vendor, cap=3) as c:
        lg: Any = make_helpers(c, admin)
        lg.vendor("geo")
        lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 100,
                                               "hard_cap": True}), mode="observe")
        key = c.post("/api/dev/sandbox-key", json={"team": "t", "service": "web"},
                     headers=DEV).json()["key"]
        codes = [lg.call(key, f"/p{i}").status_code for i in range(5)]
        assert codes == [200, 200, 200, 429, 429]
        assert lg.call(key, "/x").json()["error"]["code"] == "LG_SANDBOX_CAP"
        st = c.app.state.lg  # type: ignore[attr-defined]
        assert st.meters.snapshot("geo").daily_used == 0   # the production allowance is untouched
        assert len(echo_vendor.requests) == 3


def test_sandbox_key_needs_no_service_certificate_but_prod_keys_still_do(
        settings: Settings, admin: dict[str, str], echo_vendor: EchoVendor) -> None:
    strict = settings.model_copy(update={"mtls_required": True})
    with _client(strict, echo_vendor) as c:
        lg: Any = make_helpers(c, admin)
        lg.vendor("geo")
        lg.activate(policy_doc("geo"), mode="observe")
        sandbox = c.post("/api/dev/sandbox-key", json={"team": "t", "service": "web"},
                         headers=DEV).json()["key"]
        prod = lg.key()
        assert lg.call(sandbox, "/a").status_code == 200
        r = lg.call(prod, "/a")
        assert r.status_code == 401 and r.json()["error"]["code"] == "LG_MTLS_REQUIRED"
