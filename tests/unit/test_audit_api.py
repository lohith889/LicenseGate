import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import AuditEntry, ScannerDetail
from tests.unit.test_enforcement_proxy import policy_doc

SCAN = "/api/audit/scan"
FINDINGS = "/api/audit/findings"


def test_redacted_storage(tmp_path: Path, client_with_double: TestClient, register: Any,
                          admin: dict[str, str]) -> None:
    root = tmp_path / "project"
    root.mkdir()
    client = client_with_double
    client.app.state.lg.settings.scan_roots = {"project": str(root)}
    key = secrets.token_urlsafe(32)
    register(client, slug="geoapify", base_url="https://api.geoapify.com",
             auth_style="query", auth_name="apiKey", api_key=key)
    (root / "config.py").write_text(f"key='{key}'")
    response = client.post(SCAN, json={"path": "project"}, headers=admin)
    assert response.json()["results"][0]["vault_match"]
    for output in (response, client.get(FINDINGS, headers=admin),
                   client.get("/api/findings", headers=admin)):
        assert key not in output.text
    assert client.get(FINDINGS, params={"service": "other"}, headers=admin).json() == []


def test_scan_and_triage(tmp_path: Path, client_with_double: TestClient, lg: Any,
                         admin: dict[str, str]) -> None:
    client = client_with_double
    state = client.app.state.lg
    root = tmp_path / "repo"
    root.mkdir()
    state.settings.scan_roots = {"checkout": str(root)}
    (root / "web.js").write_text("fetch('https://api.geoapify.com')")
    lg.activate(policy_doc("geoapify", "https://api.geoapify.com"))
    body = {"path": "checkout"}
    assert client.post(SCAN, json=body).status_code == 401
    assert client.get(FINDINGS).status_code == 401
    assert client.post(SCAN, json={"path": "unknown"}, headers=admin).status_code == 403
    for bad in ({"path": "../other"}, {"mode": "incremental"},
                {"mode": "incremental", "changed": ["../x"]}):
        assert client.post(SCAN, json=body | bad, headers=admin).status_code == 422
    (result,) = client.post(SCAN, json=body, headers=admin).json()["results"]
    assert result["new"] and result["rule"] == "bypass"
    (item,) = client.get(FINDINGS, headers=admin).json()
    url = f"{FINDINGS}/{item['id']}"
    update = {"status": "suppressed", "reason": "false_positive"}
    assert client.patch(url, json=update).status_code == 401
    assert client.patch(url, json=update, headers=admin).status_code == 422
    update["suppressed_until"] = "2000-01-01T00:00:00Z"
    assert client.patch(url, json=update, headers=admin).status_code == 422
    update["suppressed_until"] = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    assert client.patch(url, json=update, headers=admin).json()["status"] == "suppressed"
    second = dict(body, mode="incremental", changed=["web.js"], format="sarif",
                  baseline=[result["fingerprint"]])
    sarif = client.post(SCAN, json=second, headers=admin).json()
    assert sarif["runs"][0]["results"][0]["baselineState"] == "unchanged"
    (again,) = client.get(FINDINGS, headers=admin).json()
    assert again["id"] == item["id"] and again["status"] == "suppressed"
    assert client.get(FINDINGS, headers=admin, params={"after": item["id"]}).json() == []
    with state.sessions() as session:
        row = session.get(ScannerDetail, item["id"])
        row.suppressed_until = "2000-01-01T00:00:00+00:00"
        session.commit()
    for endpoint in (FINDINGS, "/api/findings"):
        assert client.get(endpoint, headers=admin).json()[0]["status"] == "open"
    fixed = {"status": "resolved", "reason": "fixed"}
    assert client.patch(url, json=fixed, headers=admin).json()["status"] == "resolved"
    client.post(SCAN, json=body, headers=admin)
    assert client.get(FINDINGS, headers=admin).json()[0]["status"] == "open"
    with state.sessions() as session:
        entries = session.scalars(select(AuditEntry).where(
            AuditEntry.action.like("scanner.%")).order_by(AuditEntry.id)).all()
        assert len(entries) == 5 and entries[-1].details["reopened"] == [item["id"]]
    assert client.get("/api/audit/verify", headers=admin).json()["audit_log"]["ok"]
