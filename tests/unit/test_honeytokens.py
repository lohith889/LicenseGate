import io
import secrets
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import AuditEntry, Honeytoken
from app.scanner.cli import main
from app.scanner.history import MAX_COMMITS, MAX_LINE, history
from app.scanner.report import build_report
from tests.doubles.vendor import EchoVendor

URL = "/api/honeytokens"


def test_decoy(client_with_double: TestClient, lg: Any, admin: dict[str, str],
               echo_vendor: EchoVendor, caplog: pytest.LogCaptureFixture) -> None:
    client = client_with_double
    state = client.app.state.lg
    lg.vendor("geo")
    token = "lg_decoy_" + secrets.token_urlsafe(32)
    body = {"token": token}
    assert client.post(URL, json=body).status_code == 401
    assert client.post(URL, json={"token": "invalid"}, headers=admin).status_code == 422
    response = client.post(URL, json=body, headers=admin)
    assert response.status_code == 201 and token not in response.text
    identifier = response.json()["id"]
    assert client.post(URL, json=body, headers=admin).status_code == 409
    for _ in range(2):
        denied = lg.call(token, "/lookup")
        assert denied.status_code == 401 and denied.json()["error"]["code"] == "LG_KEY_INVALID"
    assert client.post(f"{URL}/{identifier}/revoke", headers=admin).status_code == 200
    assert lg.call(token).status_code == 401
    assert echo_vendor.requests == []
    (finding,) = client.get("/api/findings", headers=admin).json()
    assert finding["rule_id"] == "HONEYTOKEN_USED"
    assert client.get("/api/meters/geo", headers=admin).json()["daily_used"] == 0
    with state.sessions() as session:
        row = session.get(Honeytoken, identifier)
        assert not row.active and len(row.digest) == 64
        records = session.scalars(select(AuditEntry).order_by(AuditEntry.id)).all()
        assert [r.action for r in records if r.action.startswith("honeytoken.")] == [
            "honeytoken.register", "honeytoken.detected", "honeytoken.detected", "honeytoken.revoke"]
        assert token not in str([(r.target, r.details) for r in records])
    assert client.get("/api/audit/verify", headers=admin).json()["audit_log"]["ok"]
    assert token not in caplog.text + str(finding) + client.get("/api/usage", headers=admin).text


def test_history(client_with_double: TestClient, register: Any, lg: Any, tmp_path: Path,
                 admin: dict[str, str], capsys: pytest.CaptureFixture[str],
                 monkeypatch: pytest.MonkeyPatch) -> None:
    state = client_with_double.app.state.lg
    vendor = secrets.token_urlsafe(32)
    register(client_with_double, slug="geo", base_url="https://api.geo.example.com",
             auth_style="query", auth_name="apiKey", api_key=vendor)
    decoy = "lg_decoy_" + secrets.token_urlsafe(32)
    client_with_double.post(URL, json={"token": decoy}, headers=admin)
    virtual = lg.key()
    revision = "a" * 40
    patch = (f"{revision}\n\ndiff --git a/example b/example\n--- a/example\n+++ b/example\n"
             f"@@ -1 +7,3 @@\n-{vendor}\n+KEY='{vendor}'\n+{decoy}\n+{virtual}\n").encode()
    findings = history(io.BytesIO(patch), "web", state)
    assert [f.site.line for f in findings] == [7, 8, 9]
    assert all(f.revision == revision and f.confidence == "proven" for f in findings)
    assert findings[0].vault_match
    report = build_report(findings)
    monkeypatch.setenv("LG_MASTER_KEY", state.settings.master_key.get_secret_value())
    monkeypatch.setenv("LG_KEY_HMAC_SECRET", state.settings.key_hmac_secret.get_secret_value())
    monkeypatch.setattr("sys.stdin", io.TextIOWrapper(io.BytesIO(patch)))
    assert main(["scan", str(tmp_path / "checkout"), "--service", "web", "--history-stdin",
                 "--reviewed-db", str(tmp_path / "lg.db"), "--fail-on-new-high"]) == 1
    output = capsys.readouterr().out + str(report.sarif())
    assert all(key not in output for key in (vendor, decoy, virtual))
    for bad in (b"", patch.rstrip().rsplit(b"\n", 1)[0], patch + b"+extra\n",
                patch.replace(b"+7,3", b"+7,4") + patch,
                b"x" * (MAX_LINE + 1), (revision.encode() + b"\n") * (MAX_COMMITS + 1),
                patch.replace(b"+++ b/example", b"+++ b/../unsafe")):
        with pytest.raises(ValueError):
            history(io.BytesIO(bad), "web", state)


def test_history_corpus(client_with_double: TestClient, register: Any, lg: Any,
                        admin: dict[str, str]) -> None:
    state = client_with_double.app.state.lg
    vendor = secrets.token_urlsafe(32)
    register(client_with_double, slug="geo", base_url="https://api.geo.example.com",
             auth_style="query", auth_name="apiKey", api_key=vendor)
    decoy = "lg_decoy_" + secrets.token_urlsafe(32)
    identifier = client_with_double.post(URL, json={"token": decoy}, headers=admin).json()["id"]
    client_with_double.post(f"{URL}/{identifier}/revoke", headers=admin).raise_for_status()
    keys = {"vendor_key": vendor, "virtual_key": lg.key(), "honeytoken": decoy}
    patches = []
    expected = set()
    for i in range(50):
        revision = format(i, "040x" if i % 2 else "064x")
        path = f"config {i}.txt"
        lines = [revision, f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}",
                 "@@ -1,2 +1,5 @@", f"-{vendor}", f" {decoy}", "+KEY=placeholder"]
        for line, (kind, key) in enumerate(keys.items(), 3):
            prefix = ["KEY=", "++ ", "é ", "Bearer ", 'value="'][i % 5]
            lines.append(f'+{prefix}{key}"')
            expected.add((revision, path, line, len(prefix.encode()), "security." + kind))
        patches.append(("\r\n" if i % 2 else "\n").join(lines) + "\n")
    findings = history(io.BytesIO("".join(patches).encode()), "web", state)
    actual = {(f.revision, f.site.file, f.site.line, f.site.column, f.clause) for f in findings}
    assert len(findings) == len(expected) == 150
    assert actual == expected
    assert all(f.confidence == "proven" for f in findings)
