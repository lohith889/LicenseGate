import json
from pathlib import Path

from scripts.annotate_scan import annotations

from app.scanner.inputs import assignments
from app.scanner.report import build_report
from app.scanner.scan import Finding, Site


def test_multiline_toml() -> None:
    source = '[project]\ndeps = [\n "item",\n]\nKEY="FAKE"\n'
    assert list(assignments("pyproject.toml", source)) == [
        ("deps", "item", 2), ("KEY", "FAKE", 5)]


def test_annotations(tmp_path: Path) -> None:
    original = Finding(service="app", site=Site(file="a.py", line=1, column=0),
                       rule="tls", confidence="proven", sha256="")
    new = original.model_copy(update={"site": Site(file="b,\n::x%.py", line=3, column=1)})
    baseline = build_report([original])
    report = build_report([original, new], baseline)
    path = tmp_path / "scan.sarif"
    path.write_text(json.dumps(report.sarif()))
    assert report.failed()
    assert annotations(path) == [
        "::error file=candidate/b%2C%0A%3A%3Ax%25.py,line=3::LicenseGate tls"]
    assert not build_report([original], baseline).failed()
