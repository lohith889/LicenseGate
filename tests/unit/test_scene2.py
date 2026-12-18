from pathlib import Path

import pytest

from app.scanner.cli import main


def test_sandbox_fix(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "client.py"
    source = (b"import os, requests\r\n"
              b"requests.get('https://api.geoapify.com/v1/geocode/search', timeout=5)\r\n")
    path.write_bytes(source)
    args = ["scan", str(tmp_path), "--service", "search", "--host", "geoapify=api.geoapify.com",
            "--format", "text", "--sandbox-gate", "https://localhost:8443", "--fail-on-new-high"]
    assert main(args) == 1
    report = capsys.readouterr().out
    assert '"client.py":2:1 bypass geoapify' in report
    review = report.split("--apply ")[1].split()[0]
    assert path.read_bytes() == source
    path.write_bytes(source + b"# changed")
    assert main([*args, "--apply", review]) == 2
    assert path.read_bytes() == source + b"# changed"
    path.write_bytes(source)
    assert main([*args, "--apply", review]) == 0
    assert "0 findings" in capsys.readouterr().out
    fixed = path.read_bytes()
    assert b"https://localhost:8443/proxy/geoapify/v1/geocode/search" in fixed
    assert b"LG_VIRTUAL_KEY" in fixed and b"LG_CA_BUNDLE" in fixed
    assert b"allow_redirects=False" in fixed and b"timeout=5)\r\n" in fixed
    assert main([*args, "--apply", review]) == 2
