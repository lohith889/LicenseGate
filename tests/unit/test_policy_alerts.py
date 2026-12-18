"""A fired policy alert becomes one POLICY_ALERT finding per vendor, tag and day."""

from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import ComplianceFinding
from tests.unit.test_enforcement_proxy import policy_doc


def test_alert_rule_records_one_finding_per_day(
        client_with_double: TestClient, lg: Any) -> None:
    lg.vendor("geo")
    rules = [{"when": "quota_pct >= 50", "action": "alert", "params": {"channels": ["email:ops"]}}]
    lg.activate(policy_doc("geo", billing={"meter": "requests", "daily_quota": 4, "hard_cap": True},
                           enforcement_rules=rules), mode="observe")
    key = lg.key()
    for i in range(4):
        lg.call(key, f"/p{i}")
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    with st.sessions() as s:
        rows = list(s.scalars(select(ComplianceFinding).where(
            ComplianceFinding.rule_id == "POLICY_ALERT")))
    assert len(rows) == 1 and "rule#0 fired" in rows[0].evidence_redacted
