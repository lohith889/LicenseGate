import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from scripts.policy_summary import summary

from app.scanner.cli import main
from tests.unit.test_enforcement_proxy import policy_doc


def test_policy_proposal(client_with_double: TestClient, lg: Any, admin: dict[str, str],
                         tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    c = client_with_double
    lg.vendor("geo")
    lg.activate(policy_doc("geo"))
    key = lg.key()
    for _ in range(2):
        response = lg.call(key)
        assert response.status_code == 200
    proposal = {"vendor": "geo", "base_version": 1, "daily": 1}
    path = tmp_path / "proposal.json"
    path.write_text(json.dumps(proposal))
    args = ["policy", "diff", str(path), "--db", str(tmp_path / "lg.db")]
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["requests"] == 2 and result["would_refuse"] == 1
    url = "/api/licenses/proposals"
    assert c.post(url, json=proposal).status_code in (401, 403)
    for changes in ({"daily": 10}, {"daily": 0}, {"base_version": 2}, {"mode": "enforce"}):
        assert c.post(url, headers=admin, json={**proposal, **changes}).status_code in (409, 422)
    assert main([*args, "--pr"]) == 0
    packet = json.loads(capsys.readouterr().out)
    head = tmp_path / "policies"
    head.mkdir()
    report = head / "geo.json"
    report.write_text(json.dumps(packet))
    assert "simulated refusals 1" in summary(tmp_path / "base", head)
    report.write_text(json.dumps({**packet, "requests": 0}))
    with pytest.raises(ValueError):
        summary(tmp_path / "base", head)
    r = c.post(url, headers=admin, json={**packet, "would_refuse": 0})
    assert r.status_code == 201
    assert r.json()["replay"] == result and r.json()["status"] == "in_review"
    lid = r.json()["id"]
    endpoint = f"/api/licenses/{lid}/"
    assert c.post(endpoint + "approve", headers=admin).status_code == 422
    assert c.post(endpoint + "confirm", headers=admin,
                  json={"fields": ["billing.internal_allowance"]}).status_code == 200
    assert c.post(endpoint + "approve", headers=admin).status_code == 200
    enforce = {"mode": "enforce"}
    assert c.post(endpoint + "activate", headers=admin, json=enforce).status_code == 409
    assert c.post(endpoint + "activate", headers=admin).json()["activation_mode"] == "observe"
    response = lg.call(key)
    assert response.status_code == 200
    assert c.post(endpoint + "mode", headers=admin, json=enforce).status_code == 200
    response = lg.call(key)
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "LICENSE_QUOTA_EXCEEDED"
    assert main(args) == 2


def test_stale_proposal(client_with_double: TestClient, lg: Any, admin: dict[str, str]) -> None:
    c = client_with_double
    lg.activate(policy_doc("geo"))
    r = c.post("/api/licenses/proposals", headers=admin,
               json={"vendor": "geo", "base_version": 1, "daily": 2})
    endpoint = f"/api/licenses/{r.json()['id']}/"
    assert c.post(endpoint + "confirm", headers=admin,
                  json={"fields": ["billing.internal_allowance"]}).status_code == 200
    assert c.post(endpoint + "approve", headers=admin).status_code == 200
    lg.activate(policy_doc("geo"))
    assert c.post(endpoint + "activate", headers=admin).status_code == 409
