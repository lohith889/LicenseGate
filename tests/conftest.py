from __future__ import annotations

import os
import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import Settings
from app.db.models import License
from app.main import create_app
from app.security.http_client import TransportPolicy, make_client
from app.state import ClientFactory
from tests.doubles.vendor import EchoVendor

BASE = "https://api.geo.example.com"

# Live-vendor test keys come from the gitignored .env; real environment variables win.
for _name, _value in dotenv_values(Path(__file__).resolve().parents[1] / ".env").items():
    if _value and _name.startswith("LG_TEST_"):
        os.environ.setdefault(_name, _value)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        database_url=f"sqlite:///{tmp_path / 'lg.db'}",
        master_key=Fernet.generate_key().decode(),
        key_hmac_secret=secrets.token_urlsafe(32),
        admin_token=secrets.token_urlsafe(32),
        _env_file=None,
    )


@pytest.fixture
def admin(settings: Settings) -> dict[str, str]:
    return {"authorization": f"Bearer {settings.admin_token.get_secret_value()}"}


def double_factory(vendor: EchoVendor) -> ClientFactory:
    def factory(policy: TransportPolicy, timeout: float):  # type: ignore[no-untyped-def]
        return make_client(policy, timeout=timeout, test_transport=vendor.transport)
    return factory


@pytest.fixture
def echo_vendor() -> EchoVendor:
    return EchoVendor()


@pytest.fixture
def client_with_double(settings: Settings, echo_vendor: EchoVendor) -> Iterator[TestClient]:
    with TestClient(create_app(settings, client_factory=double_factory(echo_vendor))) as c:
        yield c


@pytest.fixture
def real_client(settings: Settings) -> Iterator[TestClient]:
    """App wired to the real outbound client factory (verified TLS, real internet)."""
    with TestClient(create_app(settings)) as c:
        yield c


@pytest.fixture
def register(admin: dict[str, str]) -> Callable[..., Any]:
    def _register(client: TestClient, **vendor: Any) -> dict[str, Any]:
        r = client.post("/api/vendors", json=vendor, headers=admin)
        assert r.status_code == 201, r.text
        return r.json()
    return _register


@pytest.fixture
def issue_key(admin: dict[str, str]) -> Callable[..., dict[str, Any]]:
    def _issue(client: TestClient, **kw: Any) -> dict[str, Any]:
        body = {"team": "product", "service": "web-bff", "env": "prod", **kw}
        r = client.post("/api/keys", json=body, headers=admin)
        assert r.status_code == 201, r.text
        return r.json()
    return _issue


def make_helpers(client: TestClient, admin: dict[str, str]) -> Any:
    """Helpers bound to one client: register a vendor, activate a policy, call the proxy."""

    class Helpers:
        def vendor(self, slug: str, base: str = BASE) -> None:
            r = client.post("/api/vendors", json={"slug": slug, "base_url": base}, headers=admin)
            assert r.status_code == 201, r.text

        def activate(self, doc: dict[str, Any], mode: str = "enforce",
                     approval_refused: bool = False) -> Any:
            st = client.app.state.lg  # type: ignore[attr-defined]
            with st.sessions() as s:
                version = len(list(s.scalars(select(License).where(
                    License.vendor_slug == doc["vendor"])))) + 1
                row = License(
                    vendor_slug=doc["vendor"], version=version, status="draft",
                    archetype="hard_quota", policy=doc, field_meta={}, confirmed_fields=[],
                    acknowledged_warnings=[], validator_snapshot=[], source_sha256="0" * 64,
                    source_excerpt="", created_by="alice", created_at="2026-12-18T00:00:00+00:00",
                    updated_at="2026-12-18T00:00:00+00:00")
                s.add(row)
                s.commit()
                lid = row.id
            actor = {**admin, "x-lg-actor": "bob"}
            assert client.post(f"/api/licenses/{lid}/submit", headers=actor).status_code == 200
            view = client.get(f"/api/licenses/{lid}/review", headers=admin).json()
            acknowledge = [f"{i['code']}@{i['path']}" for i in view["issues"]
                           if i["severity"] == "warning"]
            r = client.post(f"/api/licenses/{lid}/approve", headers=actor,
                            json={"acknowledge_warnings": acknowledge})
            if approval_refused:
                return r
            assert r.status_code == 200, r.text
            r = client.post(f"/api/licenses/{lid}/activate", headers=actor, json={"mode": mode})
            assert r.status_code == 200, r.text
            return int(lid)

        def key(self, **kw: Any) -> str:
            body = {"team": "product", "service": "web-bff", "env": "prod", **kw}
            r = client.post("/api/keys", json=body, headers=admin)
            assert r.status_code == 201, r.text
            return str(r.json()["key"])

        def call(self, key: str, path: str = "/x", vendor: str = "geo", method: str = "GET",
                 **kw: Any) -> Any:
            return client.request(method, f"/proxy/{vendor}{path}", headers={"x-lg-key": key},
                                  **kw)

    return Helpers()


@pytest.fixture
def lg(client_with_double: TestClient, admin: dict[str, str]) -> Any:
    return make_helpers(client_with_double, admin)
