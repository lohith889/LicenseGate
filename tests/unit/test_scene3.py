"""Exercise the PR workflow's catalog and baseline against inert source files."""
import json
import shlex
from pathlib import Path
from urllib.parse import urlsplit

import pytest
import yaml
from scripts.annotate_scan import annotations
from scripts.seed_tabletonight import VENDORS

from app.scanner.cli import main


def test_pr_gate(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    workflow = yaml.safe_load(Path(".github/workflows/licensegate-pr.yml").read_bytes())
    steps = workflow["jobs"]["scan"]["steps"]
    script = next(step["run"] for step in steps if "args=(" in step.get("run", ""))
    args = shlex.split(script.split("args=(", 1)[1].split(")", 1)[0])
    assert set(args[3::2]) == {
        f"{slug}={urlsplit(config[0]).hostname}" for slug, config in VENDORS.items()
    } | {"open-meteo-geocoding=geocoding-api.open-meteo.com"}
    root = tmp_path / "repo"
    root.mkdir()
    imports = "import requests, os\n"
    direct = "data = requests.get('https://api.geoapify.com/search').json()\n"
    (root / "legacy.py").write_text(imports + direct)
    baseline = tmp_path / "base.json"
    assert main(["scan", str(root), *args]) == 0
    baseline.write_text(capsys.readouterr().out)
    gate = ["scan", str(root), *args, "--baseline", str(baseline),
            "--format", "sarif", "--fail-on-new-high"]
    path = root / "lookup.py"
    report = tmp_path / "scan.sarif"
    path.write_text(imports + direct)
    assert main(gate) == 1
    report.write_text(capsys.readouterr().out)
    assert annotations(report) == ["::error file=lookup.py,line=2::LicenseGate bypass"]
    path.write_text(imports + direct + "redis.set('x', data, ex=61)\n"
                    "requests.post('https://api.groq.com/v1/chat', json=data)\n"
                    "requests.get('https://example.org', verify=False)\n")
    assert main(gate) == 1
    results = json.loads(capsys.readouterr().out)["runs"][0]["results"]
    assert {("cache_ttl", "note"), ("ai_forwarding", "note"), ("tls", "error")} <= {
        (item["ruleId"], item["level"]) for item in results if item["baselineState"] == "new"}
    path.write_text(imports + "data = requests.get('https://localhost:8443/proxy/geoapify/search', "
                    "headers={'X-LG-Key': os.environ['LG_VIRTUAL_KEY']}, "
                    "allow_redirects=False).json()\n")
    assert main(gate) == 0
    report.write_text(capsys.readouterr().out)
    assert annotations(report) == []
