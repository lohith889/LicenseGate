"""The gate's own TLS listener, served with a freshly generated local CA (no internet needed)."""

from __future__ import annotations

import socket
import ssl
import threading
import time
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient  # noqa: F401  (keeps fixture imports consistent)
from scripts.make_local_ca import make_ca, make_leaf
from scripts.run_gate import ListenerConfigError, check_listener

from app.main import create_app


def test_listener_rules(tmp_path: Path) -> None:
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    cert.write_text("x")
    key.write_text("x")
    assert check_listener("0.0.0.0", str(cert), str(key), dev_mode=False) is True
    assert check_listener("127.0.0.1", None, None, dev_mode=True) is False
    with pytest.raises(ListenerConfigError):
        check_listener("127.0.0.1", None, None, dev_mode=False)
    with pytest.raises(ListenerConfigError):
        check_listener("0.0.0.0", None, None, dev_mode=True)  # dev mode is loopback only
    with pytest.raises(ListenerConfigError):
        check_listener("127.0.0.1", str(cert), None, dev_mode=False)


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_gate_serves_tls_with_local_ca(tmp_path: Path, settings) -> None:  # type: ignore[no-untyped-def]
    ca_cert, ca_key = make_ca(tmp_path)
    leaf = make_leaf(tmp_path, "gate.lg.localhost", ca_cert, ca_key)
    port = _free_port()
    config = uvicorn.Config(create_app(settings), host="127.0.0.1", port=port, log_level="warning",
                            ssl_certfile=str(leaf),
                            ssl_keyfile=str(tmp_path / "gate.lg.localhost-key.pem"))
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.time() + 10
        while not server.started and time.time() < deadline:
            time.sleep(0.05)
        assert server.started

        trusted = ssl.create_default_context(cafile=str(tmp_path / "root-ca.pem"))
        r = httpx.get(f"https://localhost:{port}/healthz", verify=trusted)
        assert r.status_code == 200
        assert r.extensions["http_version"] in (b"HTTP/1.1", b"HTTP/2")

        # Without the local CA the certificate must not be trusted.
        with pytest.raises(httpx.ConnectError):
            httpx.get(f"https://localhost:{port}/healthz")
        # Plain HTTP to the TLS port is not served.
        with pytest.raises(httpx.HTTPError):
            httpx.get(f"http://localhost:{port}/healthz", timeout=3)
    finally:
        server.should_exit = True
        thread.join(timeout=10)
