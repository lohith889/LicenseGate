from pathlib import Path

import pytest
import yaml
from scripts.quota_impact import estimate, sites


def repo(root: Path, text: str) -> Path:
    folder = root / "apps/tabletonight"
    folder.mkdir(parents=True)
    (folder / "app.py").write_text(text)
    return root


def test_migration_and_repeated_site(tmp_path: Path) -> None:
    old = 'gate.call("planner", "frankfurter", "v1/latest")\n'
    geo = 'gate.call("search", "geoapify", "v2/places")\n'
    base = repo(tmp_path / "base", old + geo)
    head = repo(tmp_path / "head", geo * 2 + old.replace("v1/latest", "v2/rates"))
    report = estimate(base, head)
    assert "| frankfurter (policy v1) | 1 | 1 | +0 | unknown | unknown |" in report
    assert "| geoapify (policy v5) | 1 | 0 | +100 | +3.33% | unknown |" in report
    assert "| geoapify (policy v5) | 0 | 1 | -30 | -1% |" in estimate(head, base, 30)
    assert "No detected changes" in estimate(head, head)


def test_unknown_and_monthly(tmp_path: Path) -> None:
    source = """
raise RuntimeError("never execute")
gate.call(role="holidays", vendor="calendarific", path="holidays")
gate.call("events", "tickets-dev", "events")
gate.call("unknown", dynamic, "never-print")
gate.call("unknown", "private-name", "private-path")
"""
    base = repo(tmp_path / "base", "")
    head = repo(tmp_path / "head", source)
    report = estimate(base, head, 10)
    assert "| calendarific (policy v1) | 1 | 0 | +10 | unknown | +60% |" in report
    assert "| tickets-dev (policy v1) | 1 | 0 | +10 | unknown | unknown |" in report
    assert "| Unknown or dynamic vendor | 2 | 0 | +20" in report
    assert "private" not in report and "never" not in report
    with pytest.raises(ValueError):
        estimate(base, head, 0)


def test_incomplete(tmp_path: Path) -> None:
    base = repo(tmp_path / "base", 'gate.call("search", "geoapify", "places")')
    head = repo(tmp_path / "head", "if syntax error")
    assert "Incomplete scan" in estimate(base, head)
    assert "geoapify" not in estimate(base, head)
    assert sites(head)[1] == 1


def test_quota_workflow() -> None:
    workflow = yaml.safe_load(Path(".github/workflows/licensegate-pr.yml").read_bytes())
    jobs = workflow["jobs"]
    step, = [s for s in jobs["scan"]["steps"] if s.get("id") == "impact"]
    assert "python -I trusted/scripts/quota_impact.py trusted candidate" in step["run"]
    comment = jobs["quota-comment"]
    assert "head.repo.full_name == github.repository" in comment["if"]
    assert comment["permissions"] == {"pull-requests": "write"}
    assert not any("checkout" in s.get("uses", "") for s in comment["steps"])
