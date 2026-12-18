import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import Mock

import httpx
from fastapi.testclient import TestClient

from app.analytics.certificates import CertificateTracker
from tests.unit.test_enforcement_proxy import policy_doc

URL = "/api/reports/api-bom"


def peer(expiry: datetime) -> httpx.Response:
    stream = Mock()
    stream.get_extra_info.return_value.getpeercert.return_value = {
        "notAfter": expiry.strftime("%b %d %H:%M:%S %Y GMT")}
    return httpx.Response(200, extensions={"network_stream": stream})


def test_certificate_lifecycle(client_with_double: TestClient, lg: Any,
                               admin: dict[str, str]) -> None:
    client = client_with_double
    lg.vendor("geo")
    state = client.app.state.lg
    now = datetime.now(UTC).replace(microsecond=0)
    expiry = now + timedelta(days=31)
    state.certificates.observe(1, peer(expiry))
    state.certificates.flush(state.sessions, now=now)
    assert client.get("/api/findings", headers=admin).json() == []
    tracker = CertificateTracker()
    for days in (1, 2, 31):
        tracker.flush(state.sessions, sweep=True, now=now + timedelta(days=days))
        (finding,) = client.get("/api/findings", headers=admin).json()
        assert finding["rule_id"] == "LG-W202"
        assert finding["severity"] == ("high" if days == 31 else "medium")
    tracker.observe(1, peer(now + timedelta(days=120)))
    tracker.flush(state.sessions, now=expiry)
    (prior,) = client.get("/api/findings", headers=admin).json()
    assert prior["status"] == "resolved"
    assert client.get("/api/audit/verify", headers=admin).json()["audit_log"]["ok"]
    (component,) = client.get(URL, headers=admin).json()["vendors"]
    assert component["certificate"]["status"] == "valid"
    assert component["open_findings"] == 0


def test_inventory(client_with_double: TestClient, lg: Any, register: Any,
                   admin: dict[str, str]) -> None:
    client = client_with_double
    assert client.get(URL).status_code == 401
    secret = secrets.token_urlsafe(32)
    register(client, slug="geo", base_url="https://api.geo.example.com/private",
             auth_style="query", auth_name="apiKey", api_key=secret)
    lg.vendor("other")
    lg.activate(policy_doc("geo", "https://api.geo.example.com/private"))
    key = lg.key(service="maps")
    assert lg.call(key, "/lookup").status_code == 200
    response = client.get(URL, headers=admin)
    assert all(s not in response.text for s in (secret, key, "/private", "/lookup"))
    geo, other = response.json()["vendors"]
    assert geo["host"] == "api.geo.example.com"
    assert geo["policy"]["version"] == 1 and geo["policy"]["mode"] == "enforce"
    assert geo["certificate"] is None
    assert geo["consumers"] == [{"team": "product", "service": "maps",
                                 "environment": "prod", "logged_requests": 1}]
    assert other["policy"] is None and other["consumers"] == []
