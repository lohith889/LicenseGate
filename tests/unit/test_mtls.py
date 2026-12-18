"""mTLS between services and the proxy: identity comes from a CA-verified client certificate."""

from __future__ import annotations

import socket
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from scripts.make_local_ca import make_ca, make_leaf

from app.config import Settings
from app.main import create_app
from app.security.mtls import PEERS, MTLSProtocol
from tests.conftest import BASE, double_factory
from tests.doubles.vendor import EchoVendor


@pytest.fixture
def gate(tmp_path: Path, settings: Settings, admin: dict[str, str]) -> Iterator[dict[str, Any]]:
    settings.mtls_required = True
    ca_cert, ca_key = make_ca(tmp_path)
    server_cert = make_leaf(tmp_path, "localhost", ca_cert, ca_key)
    for service in ("web-bff", "other-svc"):
        make_leaf(tmp_path, service, ca_cert, ca_key, client=True)
    other = tmp_path / "other-ca"
    other.mkdir()
    rogue_cert, rogue_key = make_ca(other)
    make_leaf(other, "web-bff", rogue_cert, rogue_key, client=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = int(s.getsockname()[1])
    server = uvicorn.Server(uvicorn.Config(
        create_app(settings, client_factory=double_factory(EchoVendor())), host="127.0.0.1",
        port=port, log_level="warning", ssl_certfile=str(server_cert),
        ssl_keyfile=str(tmp_path / "localhost-key.pem"), ssl_ca_certs=str(tmp_path / "root-ca.pem"),
        ssl_cert_reqs=ssl.CERT_OPTIONAL, http=MTLSProtocol))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and time.time() < deadline:
        time.sleep(0.05)
    assert server.started
    trust = ssl.create_default_context(cafile=str(tmp_path / "root-ca.pem"))
    base = f"https://127.0.0.1:{port}"

    def client(service: str | None = None, ca_dir: Path | None = None) -> httpx.Client:
        folder = ca_dir or tmp_path
        cert = (str(folder / f"{service}.pem"), str(folder / f"{service}-key.pem")) \
            if service else None
        return httpx.Client(base_url=base, verify=trust, cert=cert)

    with client() as anon:
        assert anon.post("/api/vendors", json={"slug": "geo", "base_url": BASE},
                         headers=admin).status_code == 201
        issued = anon.post("/api/keys", headers=admin, json={
            "team": "product", "service": "web-bff", "env": "prod"}).json()
    yield {"client": client, "issued": issued, "admin": admin, "other_ca": other}
    server.should_exit = True
    thread.join(timeout=10)


def test_identity_is_enforced(gate: dict[str, Any]) -> None:
    key = {"x-lg-key": gate["issued"]["key"]}
    make = gate["client"]
    with make() as c:  # no certificate: the TLS handshake succeeds, the proxy refuses
        assert c.get("/healthz").status_code == 200
        r = c.get("/proxy/geo/x", headers=key)
        assert r.status_code == 401 and r.json()["error"]["code"] == "LG_MTLS_REQUIRED"
    with make("other-svc") as c:  # valid certificate of a different service
        r = c.get("/proxy/geo/x", headers=key)
        assert r.status_code == 403 and r.json()["error"]["code"] == "LG_MTLS_IDENTITY_MISMATCH"
    with make("web-bff") as c:
        assert c.get("/proxy/geo/x", headers=key).status_code == 200
        assert c.get("/proxy/geo/x", headers=key).status_code == 200  # same connection reused
        revoked = c.post(f"/api/keys/{gate['issued']['id']}/revoke", headers=gate["admin"])
        assert revoked.status_code == 200
        r = c.get("/proxy/geo/x", headers=key)
        assert r.status_code == 401 and r.json()["error"]["code"] == "LG_KEY_REVOKED"


def test_certificate_from_another_ca_is_refused_at_the_handshake(gate: dict[str, Any]) -> None:
    with gate["client"]("web-bff", gate["other_ca"]) as c, pytest.raises(httpx.HTTPError):
        c.get("/proxy/geo/x", headers={"x-lg-key": gate["issued"]["key"]})


def test_connections_are_forgotten_when_closed(gate: dict[str, Any]) -> None:
    with gate["client"]("web-bff") as c:
        c.get("/healthz")
    deadline = time.time() + 5
    while PEERS and time.time() < deadline:
        time.sleep(0.05)
    assert not PEERS
