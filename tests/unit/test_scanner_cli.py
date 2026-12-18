import json
import secrets
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.scanner.cli import main
from app.scanner.report import Report
from tests.unit.test_enforcement_proxy import policy_doc

BASE = "https://api.geoapify.com"


def test_baseline_and_sarif(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    file = root / "a #.js"
    file.write_text(f"fetch('{BASE}')")
    args = ["scan", str(root), "--service", "web", "--host", "geoapify=api.geoapify.com",
            "--fail-on-new-high"]
    assert main(args) == 1
    baseline = tmp_path / "baseline.json"
    baseline.write_text(capsys.readouterr().out)
    args.extend(["--baseline", str(baseline), "--format", "sarif"])
    assert main(args) == 0
    capsys.readouterr()
    file.write_text(f"fetch('{BASE}')\nfetch('{BASE}/second')")
    assert main(args) == 1
    report = json.loads(capsys.readouterr().out)
    assert report["version"] == "2.1.0"
    first, second = report["runs"][0]["results"]
    assert first["baselineState"] == "unchanged" and second["baselineState"] == "new"
    location = second["locations"][0]["physicalLocation"]
    assert location["artifactLocation"]["uri"] == "a%20%23.js"
    assert location["region"]["startLine"] == 2
    baseline.write_text("invalid")
    assert main(args) == 2
    assert not capsys.readouterr().out


def test_reviewed_cli(tmp_path: Path, lg: Any, client_with_double: TestClient, register: Any,
                      monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    settings = client_with_double.app.state.lg.settings
    monkeypatch.setenv("LG_MASTER_KEY", settings.master_key.get_secret_value())
    monkeypatch.setenv("LG_KEY_HMAC_SECRET", settings.key_hmac_secret.get_secret_value())
    secret = secrets.token_urlsafe(32)
    register(client_with_double, slug="geoapify", base_url=BASE,
             auth_style="query", auth_name="apiKey", api_key=secret)
    lg.activate(policy_doc("geoapify", BASE))
    (root / "client.py").write_text(f"import requests\nrequests.get('{BASE}')\nkey='{secret}'")
    args = ["scan", str(root), "--service", "svc", "--reviewed-db", str(tmp_path / "lg.db")]
    assert main(args) == 0
    output = capsys.readouterr().out
    assert secret not in output
    report = Report.model_validate_json(output)
    assert {r.rule for r in report.results} == {"bypass", "credentials"}
    assert any(r.vault_match for r in report.results)
