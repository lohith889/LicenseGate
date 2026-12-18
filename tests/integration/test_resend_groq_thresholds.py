"""Isolated allowances for Resend (defer, never drop) and Groq (model downgrade).

Resend: tested with a test double only. A live send needs explicit recipient authorization and a
settled PII decision for the Resend policy, so no live email is sent here.
Groq: two real, tiny requests (of the key's 100 a day). The budget is an isolated internal figure.
"""

from __future__ import annotations

from typing import Any

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from tests.conftest import make_helpers
from tests.unit.test_enforcement_proxy import policy_doc

RESEND = "https://api.resend.com"
GROQ = "https://api.groq.com"
BIG, SMALL = "openai/gpt-oss-120b", "openai/gpt-oss-20b"


def test_resend_critical_traffic_is_deferred_not_blocked(
        client_with_double: TestClient, admin: dict[str, str]) -> None:
    lg = make_helpers(client_with_double, admin)
    lg.vendor("resend", RESEND)
    lg.activate(policy_doc(
        "resend", RESEND, billing={"daily_quota": 100, "hard_cap": True,
                                   "internal_allowance": {"daily": 3}},
        on_limit={"mode": "defer", "params": {"retry_after": "window_reset"}},
        legal_invariants={"pii_allowed": True}))  # this test is about deferral, not PII
    notify = lg.key(service="notify-service", priority="critical")
    sent = [lg.call(notify, "/emails", vendor="resend", method="POST",
                    json={"to": ["a@example.com"], "subject": f"n{i}"}) for i in range(5)]
    assert [r.status_code for r in sent] == [200, 200, 200, 202, 202]
    meter = client_with_double.get("/api/meters/resend", headers=admin).json()
    assert meter["daily_used"] == 3  # deferred requests were not sent and not counted
    queue = client_with_double.get("/api/deferred", headers=admin).json()
    assert len(queue) == 2  # kept for later, not dropped
    assert all("a@example.com" not in str(row) for row in queue)  # the body is not readable here
    assert not [r for r in sent if r.status_code in (403, 429)]


@pytest.mark.network
def test_groq_model_is_downgraded_at_the_budget_threshold(
        real_client: TestClient, admin: dict[str, str], register: Any) -> None:
    secret = dotenv_values(".env", interpolate=False).get("LG_GROQ_API_KEY")
    if not secret:
        pytest.skip("Groq credential unavailable")
    lg = make_helpers(real_client, admin)
    register(real_client, slug="groq", base_url=GROQ, auth_style="bearer", api_key=secret)
    # Isolated budget of $1.00. A short real call costs about $0.1 at the big model's price, so
    # the first call stays under the 50% rule. The meter is then advanced locally (no vendor
    # traffic) to 60%, which is above the rule and below 100%, where on_limit would decide instead.
    lg.activate(policy_doc(
        "groq", GROQ,
        billing={"meter": "tokens", "monthly_budget_usd": 1.0, "hard_cap": False,
                 "price_per_1k_tokens": {BIG: 1.0, SMALL: 0.1}},
        enforcement_rules=[{"when": "spend_pct_of_budget >= 50", "action": "downgrade_model",
                            "params": {"from": BIG, "to": SMALL}}],
        on_limit={"mode": "alert_only"}))
    key = lg.key(service="concierge-service")

    def ask() -> Any:
        return lg.call(key, "/openai/v1/chat/completions", vendor="groq", method="POST", json={
            "model": BIG, "max_tokens": 40,
            "messages": [{"role": "user", "content": "Say hello in three words."}]})

    first = ask()
    assert first.status_code == 200, first.text[:200]
    assert first.json()["model"] == BIG  # under 50% of the budget: the caller's model is kept
    spent = real_client.get("/api/meters/groq", headers=admin).json()["spend_usd"]
    assert 0 < spent < 0.4
    real_client.app.state.lg.meters.record_cost("groq", spend_usd=0.6 - spent)
    second = ask()  # still asks for the big model; the gate rewrites it
    assert second.status_code == 200, second.text[:200]
    assert second.json()["model"] == SMALL
    usage = real_client.get("/api/usage", headers=admin).json()
    assert usage[0]["outcome"] == "downgrade_model"
    assert secret not in second.text
