from __future__ import annotations

import secrets
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.security.http_client import TransportPolicy, make_client
from app.state import ClientFactory
from tests.doubles.vendor import EchoVendor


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
