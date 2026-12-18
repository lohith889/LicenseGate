"""Phase 1 acceptance against the real internet (marker: network).

Uses real Open-Meteo (keyless) and real public TLS test hosts from badssl.com. Geoapify runs only
when LG_TEST_GEOAPIFY_KEY is set; without a key it is skipped, and the skip is reported.
"""

from __future__ import annotations

import os
import socket
import ssl

import pytest

pytestmark = pytest.mark.network

OPEN_METEO = "https://api.open-meteo.com"


def _leaf_pin(host: str) -> str:
    import hashlib
    ctx = ssl.create_default_context()
    with socket.create_connection((host, 443), timeout=10) as raw, \
            ctx.wrap_socket(raw, server_hostname=host) as tls:
        der = tls.getpeercert(binary_form=True)
    assert der
    return hashlib.sha256(der).hexdigest()


def test_real_vendor_through_proxy(real_client, register, issue_key, admin) -> None:  # type: ignore[no-untyped-def]
    register(real_client, slug="open-meteo", base_url=OPEN_METEO)
    key = issue_key(real_client, team="planning", service="planner-service")["key"]
    r = real_client.get("/proxy/open-meteo/v1/forecast",
                        params={"latitude": 40.71, "longitude": -74.01,
                                "current": "temperature_2m"},
                        headers={"x-lg-key": key})
    assert r.status_code == 200, r.text
    body = r.json()
    assert "current" in body and "temperature_2m" in body["current"]
    usage = real_client.get("/api/usage", headers=admin).json()
    assert usage[0]["outcome"] == "forwarded"
    inventory = real_client.get("/api/reports/api-bom", headers=admin).json()
    cert = inventory["vendors"][0]["certificate"]
    assert cert and cert["not_after"] > cert["observed_at"]
    assert (usage[0]["team"], usage[0]["service"]) == ("planning", "planner-service")
    assert real_client.get("/api/audit/verify", headers=admin).json()["usage_events"]["ok"]


@pytest.mark.parametrize("host", ["expired.badssl.com", "self-signed.badssl.com",
                                  "wrong.host.badssl.com", "untrusted-root.badssl.com"])
def test_bad_certificates_fail_closed(real_client, register, issue_key, admin, host: str) -> None:  # type: ignore[no-untyped-def]
    slug = host.split(".")[0]
    register(real_client, slug=slug, base_url=f"https://{host}")
    key = issue_key(real_client)["key"]
    r = real_client.get(f"/proxy/{slug}/", headers={"x-lg-key": key})
    assert r.status_code == 502, r.text
    assert r.json()["error"]["code"] == "LG_UPSTREAM_TLS_ERROR"
    findings = real_client.get("/api/findings", headers=admin).json()
    assert any(f["rule_id"] == "TLS_VERIFICATION_FAILED" for f in findings)


def test_good_certificate_control(real_client, register, issue_key) -> None:  # type: ignore[no-untyped-def]
    """Control case: a valid badssl.com host must pass, so the failures above are real."""
    register(real_client, slug="badssl-ok", base_url="https://badssl.com")
    key = issue_key(real_client)["key"]
    assert real_client.get("/proxy/badssl-ok/", headers={"x-lg-key": key}).status_code == 200


def test_pin_match_and_mismatch(real_client, register, issue_key, admin) -> None:  # type: ignore[no-untyped-def]
    pin = _leaf_pin("api.open-meteo.com")
    register(real_client, slug="om-pinned", base_url=OPEN_METEO, pin_sha256=[pin])
    register(real_client, slug="om-badpin", base_url=OPEN_METEO, pin_sha256=["0" * 64])
    key = issue_key(real_client)["key"]
    params = {"latitude": 40.71, "longitude": -74.01, "current": "temperature_2m"}
    ok = real_client.get("/proxy/om-pinned/v1/forecast", params=params, headers={"x-lg-key": key})
    assert ok.status_code == 200, ok.text
    bad = real_client.get("/proxy/om-badpin/v1/forecast", params=params, headers={"x-lg-key": key})
    assert bad.status_code == 502 and bad.json()["error"]["code"] == "LG_UPSTREAM_PIN_MISMATCH"
    findings = real_client.get("/api/findings", headers=admin).json()
    assert any(f["rule_id"] == "TLS_PIN_MISMATCH" for f in findings)


@pytest.mark.skipif(not os.environ.get("LG_TEST_GEOAPIFY_KEY"),
                    reason="LG_TEST_GEOAPIFY_KEY not set (real Geoapify key needed)")
def test_keyed_vendor_geoapify(real_client, register, issue_key) -> None:  # type: ignore[no-untyped-def]
    vendor_key = os.environ["LG_TEST_GEOAPIFY_KEY"]
    register(real_client, slug="geoapify", base_url="https://api.geoapify.com",
             auth_style="query", auth_name="apiKey", api_key=vendor_key)
    key = issue_key(real_client, team="discovery", service="search-service")["key"]
    r = real_client.get("/proxy/geoapify/v1/geocode/search", params={"text": "Times Square, NY"},
                        headers={"x-lg-key": key})
    assert r.status_code == 200, r.text
    assert vendor_key not in r.text
    assert r.json().get("features")


async def test_real_world_pdf_is_parsed() -> None:
    """A real public PDF (6-page IRS form) parses into page-tagged text over verified TLS."""
    from app.compiler.fetch import fetch_text
    text = await fetch_text("https://www.irs.gov/pub/irs-pdf/fw9.pdf")
    assert text.count("[[page ") == 6 and "Taxpayer" in text


def test_real_vendor_is_stopped_by_an_internal_allowance(real_client, admin) -> None:  # type: ignore[no-untyped-def]
    """Real enforcement on a real vendor: three real Open-Meteo calls, then LicenseGate refuses.

    The allowance (3 a day) is far below Open-Meteo's own limit, so the real quota is never
    approached. The fourth call is refused by the proxy and never leaves this machine.
    """
    from tests.conftest import make_helpers
    from tests.unit.test_enforcement_proxy import policy_doc

    lg = make_helpers(real_client, admin)
    lg.vendor("open-meteo", OPEN_METEO)
    lg.activate(policy_doc(
        "open-meteo", OPEN_METEO,
        billing={"meter": "requests", "daily_quota": 5000, "hard_cap": True,
                 "internal_allowance": {"daily": 3}},
        on_limit={"mode": "block"}))
    key = lg.key(team="planning", service="planner-service")
    params = {"latitude": 40.71, "longitude": -74.01, "current": "temperature_2m"}
    statuses = [lg.call(key, "/v1/forecast", vendor="open-meteo", params=params).status_code
                for _ in range(3)]
    assert statuses == [200, 200, 200]
    refused = lg.call(key, "/v1/forecast", vendor="open-meteo", params=params)
    assert refused.status_code == 403
    assert refused.json()["error"]["code"] == "LICENSE_QUOTA_EXCEEDED"
    meters = real_client.get("/api/meters/open-meteo", headers=admin).json()
    assert meters["daily_used"] == 3 and meters["effective_quota"] == 3
    usage = [u["outcome"] for u in real_client.get("/api/usage", headers=admin).json()]
    assert usage.count("forwarded") == 3 and "enforced:block:on_limit:block" in usage
