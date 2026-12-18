from __future__ import annotations

import sys
from pathlib import Path

import pytest

from app import devcli


@pytest.fixture(autouse=True)
def isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(devcli, "CONFIG", tmp_path / "home" / "config.json")
    monkeypatch.delenv("LG_DEV_TOKEN", raising=False)


def test_login_rejects_plain_http_and_saves_https(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit, match="https"):
        devcli.main(["login", "--gate-url", "http://gate.example"])
    assert devcli.main(["login", "--gate-url", "https://gate.example/"]) == 0
    assert '"gate_url": "https://gate.example"' in devcli.CONFIG.read_text(encoding="utf-8")


def test_init_needs_a_token_and_never_prints_the_key(
        monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    devcli.main(["login", "--gate-url", "https://gate.example"])
    with pytest.raises(SystemExit, match="LG_DEV_TOKEN"):
        devcli.main(["init", "--team", "t", "--service", "web"])
    monkeypatch.setenv("LG_DEV_TOKEN", "x")

    async def fake(cfg: dict[str, str], token: str, team: str, service: str) -> dict[str, object]:
        return {"key": "lg_dev_web_SECRETVALUE", "prefix": "lg_dev_web_ab", "daily_request_cap": 25,
                "expires_at": "2027-01-01T00:00:00+00:00"}

    monkeypatch.setattr(devcli, "_issue", fake)
    assert devcli.main(["init", "--team", "t", "--service", "web"]) == 0
    printed = capsys.readouterr().out
    assert "SECRETVALUE" not in printed and "lg_dev_web_ab" in printed
    assert "LG_VIRTUAL_KEY=lg_dev_web_SECRETVALUE" in Path(".lg/sandbox.env").read_text()
    assert ".lg/" in Path(".gitignore").read_text().split()


def test_dev_runs_a_command_with_the_sandbox_environment(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="lg init"):
        devcli.main(["dev", "--", sys.executable, "-c", "pass"])
    Path(".lg").mkdir()
    Path(".lg/sandbox.env").write_text("LG_GATE_URL=https://g\nLG_VIRTUAL_KEY=k\n")
    out = tmp_path / "seen.txt"
    code = (f"import os,pathlib;pathlib.Path({str(out)!r}).write_text("
            "os.environ['LG_GATE_URL']+' '+os.environ['LG_VIRTUAL_KEY'])")
    assert devcli.main(["dev", "--", sys.executable, "-c", code]) == 0
    assert out.read_text() == "https://g k"
