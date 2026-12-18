"""pii_allowed=false: the detector (table-driven) and the proxy behaviour in both modes.

Vendors are the test-only EchoVendor double. Card numbers below are standard public test
numbers and the email and phone values are fake placeholders.
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.db.models import ComplianceFinding
from app.proxy.pii import find_pii
from tests.doubles.vendor import EchoVendor
from tests.unit.test_enforcement_proxy import outcomes, policy_doc


@pytest.mark.parametrize("text,expected", [
    ("name=Ada&to=ada%40example.test", ["email"]),
    ("call +1 202 555 0143 now", ["phone"]),
    ("call (202) 555-0143", ["phone"]),
    ("card 4111 1111 1111 1111", ["card"]),
    ("card 4111-1111-1111-1112", []),                # fails the Luhn check
    ("lat=40.7128&lon=-74.0060&limit=10", []),       # coordinates are not phones
    ("order 1234567890123456789012", []),            # too long for a card
    ("q=italian restaurants New York City", []),
    ("", []),
])
def test_detector_table(text: str, expected: list[str]) -> None:
    assert find_pii([text]) == expected


def test_detector_reads_bytes_and_never_returns_values() -> None:
    out = find_pii([b'{"to": "ada@example.test"}'])
    assert out == ["email"]


def _setup(lg: Any, pii_allowed: bool, mode: str) -> str:
    lg.vendor("geo")
    lg.activate(policy_doc("geo", legal_invariants={"pii_allowed": pii_allowed}), mode=mode)
    return str(lg.key())


def test_enforce_refuses_personal_data_and_does_not_forward(
        client_with_double: TestClient, lg: Any, echo_vendor: EchoVendor) -> None:
    key = _setup(lg, False, "enforce")
    r = lg.call(key, "/mail", method="POST", json={"to": "ada@example.test"})
    assert r.status_code == 403 and r.json()["error"]["code"] == "LG_PII_BLOCKED"
    assert "ada@example.test" not in r.text
    assert echo_vendor.requests == []
    assert "LG_PII_BLOCKED" in outcomes(client_with_double)


def test_enforce_still_allows_clean_requests(
        client_with_double: TestClient, lg: Any, echo_vendor: EchoVendor) -> None:
    key = _setup(lg, False, "enforce")
    assert lg.call(key, "/search?q=pizza").status_code == 200
    assert len(echo_vendor.requests) == 1


def test_observe_sends_but_records_a_finding_without_the_value(
        client_with_double: TestClient, lg: Any, echo_vendor: EchoVendor) -> None:
    key = _setup(lg, False, "observe")
    r = lg.call(key, "/mail", method="POST", json={"to": "ada@example.test"})
    assert r.status_code == 200 and len(echo_vendor.requests) == 1
    st = client_with_double.app.state.lg  # type: ignore[attr-defined]
    with st.sessions() as s:
        rows = list(s.scalars(select(ComplianceFinding).where(
            ComplianceFinding.rule_id == "PII_TO_VENDOR")))
    assert len(rows) == 1 and "email" in rows[0].evidence_redacted
    assert "ada@example.test" not in rows[0].evidence_redacted


def test_pii_allowed_true_is_not_checked(
        client_with_double: TestClient, lg: Any, echo_vendor: EchoVendor) -> None:
    key = _setup(lg, True, "enforce")
    assert lg.call(key, "/mail", method="POST",
                   json={"to": "ada@example.test"}).status_code == 200
