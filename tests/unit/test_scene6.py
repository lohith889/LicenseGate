from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient
from scripts.lifecycle_handoff import call_lines, export
from sqlalchemy import select

from app.db.models import ComplianceFinding
from tests.doubles.vendor import EchoVendor


@pytest.mark.parametrize("header", ["Sunset", "Deprecation"])
def test_lifecycle_link(client_with_double: TestClient, lg: Any, echo_vendor: EchoVendor,
                        header: str) -> None:
    lg.vendor("geo")
    echo_vendor.extra_headers = {header: "private-value"}
    key = lg.key()
    for _ in range(2):
        result = lg.call(key, "/v1/latest?private=value")
        assert result.status_code == 200
    source = 'raise RuntimeError()\ngate.call("planner", "geo", "v1/latest")'
    with client_with_double.app.state.lg.sessions() as db:
        finding, = db.scalars(select(ComplianceFinding))
        assert finding.evidence_redacted.endswith("Usage event #1")
        config, index = export(db, finding.id, 1, source)
        endpoint, = yaml.safe_load(config)["apis"]["geo"]["endpoints"]
        assert endpoint["probe"] is False
        assert endpoint["path"] == "/proxy/geo/v1/latest"
        assert index.splitlines()[1] == 'gate.request("GET", "/proxy/geo/v1/latest")'
        assert "private" not in config + index + finding.evidence_redacted
        assert "RuntimeError" not in index
        with pytest.raises(ValueError, match="Wrong usage event"):
            export(db, finding.id, 2, source)
        finding.evidence_redacted = "Vendor sent a lifecycle header"
        assert "candidate only" in export(db, finding.id, 1, source)[0]
        finding.status = "fixed"
        with pytest.raises(ValueError):
            export(db, finding.id, 1, source)


def test_gate_matches_literal_method_and_path() -> None:
    source = """
gate.call("planner", "fx", "latest", method="POST")
gate.call("planner", "fx", dynamic)
gate.call("planner", "fx", "latest", **options)
gate.call("planner", "different", "latest")
"""
    assert call_lines(source, "fx", "/latest", "GET") == []
    assert call_lines(source, "fx", "/latest", "POST") == [2]
