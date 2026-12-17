"""Phase 2 acceptance with REAL documents and the REAL Groq model (markers: network, llm).

Each run makes three Groq requests (limit on this key: 100/day, 8000 tokens/minute) and three
page fetches. It is skipped when no Groq key is available (env LG_GROQ_API_KEY or the gitignored
.env). Expected values are facts printed on the vendors' own pages when this test was written;
if a vendor changes its page, update the expectation and note it in PROGRESS.md.
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from cryptography.fernet import Fernet
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

pytestmark = [pytest.mark.network, pytest.mark.llm]

REPO = Path(__file__).resolve().parents[2]
ALWAYS = ["billing.hard_cap", "legal_invariants.allow_ai_forwarding",
          "legal_invariants.allowed_environments", "legal_invariants.max_cache_ttl_seconds",
          "legal_invariants.pii_allowed"]

VENDORS = {
    "resend": ("https://api.resend.com", "critical",
               "https://resend.com/docs/knowledge-base/account-quotas-and-limits"),
    "ticketmaster": ("https://app.ticketmaster.com", "standard",
                     "https://developer.ticketmaster.com/products-and-docs/apis/getting-started/"),
    "calendarific": ("https://calendarific.com", "optional", "https://calendarific.com/pricing"),
}


def _groq_key() -> str | None:
    if os.environ.get("LG_GROQ_API_KEY"):
        return os.environ["LG_GROQ_API_KEY"]
    env = REPO / ".env"
    if env.is_file():
        m = re.search(r"^LG_GROQ_API_KEY=(.+)$", env.read_text(encoding="utf-8"), re.M)
        if m:
            return m.group(1).strip().strip('"')
    return None


@pytest.fixture(scope="module")
def api(tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[TestClient, dict[str, str]]]:
    key = _groq_key()
    if not key:
        pytest.skip("no Groq key (set LG_GROQ_API_KEY or add it to .env)")
    tmp = tmp_path_factory.mktemp("phase2")
    settings = Settings(
        database_url=f"sqlite:///{tmp / 'lg.db'}", master_key=Fernet.generate_key().decode(),
        key_hmac_secret=secrets.token_urlsafe(32), admin_token=secrets.token_urlsafe(32),
        groq_api_key=key, _env_file=None)  # type: ignore[call-arg]
    headers = {"authorization": f"Bearer {settings.admin_token.get_secret_value()}",
               "x-lg-actor": "tester"}
    with TestClient(create_app(settings)) as client:
        yield client, headers


@pytest.fixture(scope="module")
def drafts(api: tuple[TestClient, dict[str, str]]) -> dict[str, dict[str, Any]]:
    client, headers = api
    out: dict[str, dict[str, Any]] = {}
    for i, (slug, (base_url, crit, url)) in enumerate(VENDORS.items()):
        if i:
            import time
            time.sleep(25)  # stay under the 8000 tokens/minute limit between requests
        r = client.post("/api/licenses/compile", headers=headers, json={
            "vendor_slug": slug, "base_url": base_url, "source_url": url, "criticality": crit})
        assert r.status_code == 201, r.text
        out[slug] = r.json()
    return out


def test_real_extractions_are_cited_and_verified(drafts: dict[str, dict[str, Any]]) -> None:
    """Model output varies between runs, so assert the invariant, not exact wording.

    Invariant: a value is trusted only if its quote was found in the fetched page; any value
    whose quote was not found has confidence 0 and is listed for human confirmation.
    """
    key_facts = {"resend": "billing.daily_quota", "ticketmaster": "billing.daily_quota",
                 "calendarific": "billing.monthly_quota"}
    for slug, view in drafts.items():
        assert view["status"] == "draft" and view["valid"] is True, (slug, view["issues"])
        cited = {p: f for p, f in view["fields"].items() if f["source"] == "llm"}
        assert cited, slug
        for path, f in cited.items():
            assert "\ufffd" not in f["quote"]
            if f["confidence"] == 0:
                assert path in view["low_confidence_unconfirmed"], (slug, path)
        assert cited[key_facts[slug]]["confidence"] > 0, (slug, cited[key_facts[slug]])
        assert view["low_confidence_unconfirmed"] == sorted(
            set(ALWAYS) | {p for p, f in cited.items() if f["confidence"] < 0.7}), slug


def test_values_match_what_the_vendor_pages_say(drafts: dict[str, dict[str, Any]]) -> None:
    resend = drafts["resend"]["policy"]["billing"]
    assert resend["daily_quota"] == 100 and resend["monthly_quota"] == 3000
    assert resend["hard_cap"] is True
    tm = drafts["ticketmaster"]["policy"]["billing"]
    assert tm["daily_quota"] == 5000 and tm["burst_limit"] == 5 and tm["hard_cap"] is True
    cal = drafts["calendarific"]["policy"]["billing"]
    assert cal["monthly_quota"] == 500 and cal["daily_quota"] is None


def drafts_hard_cap_default(view: dict[str, Any]) -> bool:
    return bool(view["fields"]["billing.hard_cap"]["source"] == "default"
                and "billing.hard_cap" in view["low_confidence_unconfirmed"])


def test_different_vendors_get_different_rule_sets(drafts: dict[str, dict[str, Any]]) -> None:
    policies = {s: d["policy"] for s, d in drafts.items()}
    on_limit = {s: p["on_limit"]["mode"] for s, p in policies.items()}
    assert on_limit["resend"] == "defer"        # critical + hard cap: never drop a confirmation
    assert on_limit["ticketmaster"] == "degrade"  # standard + hard cap
    # Calendarific's page does not say what happens beyond the quota, so hard_cap stays at the
    # safe default (false, flagged for the reviewer) and the limit mode is require_approval.
    assert on_limit["calendarific"] == "require_approval"
    assert drafts_hard_cap_default(drafts["calendarific"])
    quotas = {s: (p["billing"]["daily_quota"], p["billing"]["monthly_quota"])
              for s, p in policies.items()}
    assert len(set(quotas.values())) == 3
    assert len({repr(p) for p in policies.values()}) == 3


def test_review_and_activation_with_real_drafts(api: tuple[TestClient, dict[str, str]],
                                                 drafts: dict[str, dict[str, Any]]) -> None:
    client, headers = api
    for slug, view in drafts.items():
        lid = view["id"]
        assert client.post(f"/api/licenses/{lid}/submit", headers=headers).status_code == 200
        blocked = client.post(f"/api/licenses/{lid}/approve", headers={**headers,
                              "x-lg-actor": "reviewer"})
        assert blocked.status_code == 422, slug  # safety-critical fields not yet confirmed
        # a reviewer states the cache limit from the contract text and confirms the rest
        r = client.patch(f"/api/licenses/{lid}", headers=headers, json={"changes": {
            "legal_invariants.max_cache_ttl_seconds": 0,
            "legal_invariants.allowed_environments": ["prod", "dev"]}})
        assert r.status_code == 200, r.text
        remaining = r.json()["low_confidence_unconfirmed"]
        assert client.post(f"/api/licenses/{lid}/confirm", headers=headers,
                           json={"fields": remaining}).status_code == 200
        ok = client.post(f"/api/licenses/{lid}/approve", headers={**headers,
                         "x-lg-actor": "reviewer"})
        assert ok.status_code == 200, (slug, ok.text)
        act = client.post(f"/api/licenses/{lid}/activate", headers=headers,
                          json={"mode": "observe"})
        assert act.status_code == 200, act.text
    active = client.app.state.lg.policies  # type: ignore[attr-defined]
    assert set(active) == set(VENDORS)
    assert active["resend"].on_limit.mode == "defer"
    assert active["calendarific"].on_limit.mode == "require_approval"
    assert client.get("/api/audit/verify", headers=headers).json()["audit_log"]["ok"] is True


def test_openrouteservice_page_needs_pasted_text(api: tuple[TestClient, dict[str, str]]) -> None:
    """Honest limit: a JavaScript-rendered page yields no text; the reviewer must paste it."""
    client, headers = api
    asyncio.run(asyncio.sleep(0))
    r = client.post("/api/licenses/compile", headers=headers, json={
        "vendor_slug": "ors", "base_url": "https://api.openrouteservice.org",
        "source_url": "https://openrouteservice.org/plans/"})
    assert r.status_code == 422
    assert r.json()["error"]["code"] in ("LG_SOURCE_EMPTY", "LG_FETCH_TYPE", "LG_FETCH_STATUS")
