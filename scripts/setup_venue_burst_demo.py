"""Register the isolated ``venue-burst-demo`` vendor on the real port 8443 gate (idempotent).

- Issues local-CA mTLS client certs for ``analytics-batch``, ``partner-widget``, and
  ``booking-service`` (uses the existing ``deploy/ca/root-ca.pem``; never regenerates it).
- Registers ``venue-burst-demo`` pointing to ``https://127.0.0.1:8899`` with
  ``ca_bundle: deploy/ca/root-ca.pem`` (TLS always verified).
- Activates its policy in ``enforce`` mode (20 req/day, $0.05/call = $50/1k, 60s cache TTL,
  80% alert + enable_cache, 95% shed analytics-batch & partner-widget, 100% require_approval).
- Issues virtual keys ``TT_KEY_BATCH``, ``TT_KEY_WIDGET``, ``TT_KEY_BOOKING`` and appends any
  missing ones to the gitignored ``.env.tabletonight``.
"""

from __future__ import annotations

import os
import ssl
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from dotenv import dotenv_values

from app.db.models import License
from app.db.session import make_engine, make_sessionmaker
from scripts.make_local_ca import make_leaf

ROOT = Path(__file__).resolve().parents[1]
CA_DIR = ROOT / "deploy" / "ca"
VENDOR = "venue-burst"
VENDOR_URL = "https://127.0.0.1:8899"
GATE_URL = os.environ.get("LG_GATE_URL", "https://localhost:8443")

NEW_SERVICES = [
    ("TT_KEY_BATCH", "data", "analytics-batch", "batch"),
    ("TT_KEY_WIDGET", "partnerships", "partner-widget", "standard"),
    ("TT_KEY_BOOKING", "reservations", "booking-service", "critical"),
]


def ensure_client_certs() -> None:
    ca_cert = x509.load_pem_x509_certificate((CA_DIR / "root-ca.pem").read_bytes())
    ca_key = serialization.load_pem_private_key((CA_DIR / "root-ca-key.pem").read_bytes(), None)
    for _, _, service, _ in NEW_SERVICES:
        pem = CA_DIR / f"{service}.pem"
        if pem.exists():
            print(f"cert exists: {service}")
            continue
        make_leaf(CA_DIR, service, ca_cert, ca_key, client=True)  # type: ignore[arg-type]
        print(f"cert issued: {service}")


def ensure_policy_draft_in_db(db_url: str) -> int:
    engine = make_engine(db_url)
    sessions = make_sessionmaker(engine)
    doc: dict[str, Any] = {
        "vendor": VENDOR,
        "base_url": VENDOR_URL,
        "billing": {
            "meter": "requests",
            "daily_quota": 20,
            "hard_cap": False,
            "overage_per_1k_usd": 50.0,  # $0.05 per call for clear cost-savings math
        },
        "legal_invariants": {
            "transport": {
                "require_https": True,
                "min_tls": "1.2",
                "ca_bundle": str((CA_DIR / "root-ca.pem").resolve()),
            },
            "allowed_environments": ["prod"],
            "max_cache_ttl_seconds": 60,
            "allow_ai_forwarding": False,
            "pii_allowed": False,
        },
        "enforcement_rules": [
            {"when": "quota_pct >= 80", "action": "alert",
             "params": {"channels": ["console:admin"]}},
            {"when": "quota_pct >= 80", "action": "enable_cache",
             "params": {"ttl_seconds": 60}},
            {"when": "quota_pct >= 95", "action": "shed",
             "params": {"services": ["analytics-batch", "partner-widget"]}},
        ],
        "ops": {"criticality": "standard"},
        "on_limit": {"mode": "require_approval"},
    }
    now = datetime.now(UTC).isoformat()
    with sessions() as s:
        existing = s.query(License).filter(License.vendor_slug == VENDOR).first()
        if existing is not None:
            print(f"policy exists: #{existing.id} ({existing.status})")
            return int(existing.id)
        row = License(
            vendor_slug=VENDOR, version=1, status="draft", archetype="hard_quota",
            policy=doc, field_meta={}, confirmed_fields=[], acknowledged_warnings=[],
            validator_snapshot=[], source_sha256="0" * 64,
            source_excerpt="Mock vendor API: 20 req/day base, $0.05/call overage, 60s cache.",
            created_by="demo-setup", created_at=now, updated_at=now,
        )
        s.add(row)
        s.commit()
        print(f"policy draft created: #{row.id}")
        return int(row.id)


def main() -> None:
    env = dotenv_values(ROOT / ".env", interpolate=False)
    admin_tok = os.environ.get("LG_ADMIN_TOKEN") or env.get("LG_ADMIN_TOKEN") or ""
    db_url = os.environ.get("LG_DATABASE_URL") or env.get("LG_DATABASE_URL") or "sqlite:///./licensegate.db"
    assert admin_tok, "LG_ADMIN_TOKEN is required"

    ensure_client_certs()
    lic_id = ensure_policy_draft_in_db(db_url)

    ctx = ssl.create_default_context(cafile=str(CA_DIR / "root-ca.pem"))
    hdr = {"Authorization": f"Bearer {admin_tok}", "X-LG-Actor": "admin:demo-setup"}
    with httpx.Client(verify=ctx, timeout=15.0, trust_env=False, headers=hdr) as c:
        vendors = c.get(f"{GATE_URL}/api/vendors").json()
        if not any(v["slug"] == VENDOR for v in vendors):
            r = c.post(f"{GATE_URL}/api/vendors", json={
                "slug": VENDOR,
                "base_url": VENDOR_URL,
                "auth_style": "none",
                "ca_bundle": str((CA_DIR / "root-ca.pem").resolve()),
            })
            assert r.status_code == 201, r.text
            print(f"vendor registered: {VENDOR}")
        else:
            print(f"vendor exists: {VENDOR}")

        rev = c.get(f"{GATE_URL}/api/licenses/{lic_id}/review").json()
        if rev["status"] == "draft":
            assert c.post(f"{GATE_URL}/api/licenses/{lic_id}/submit").status_code == 200
            rev = c.get(f"{GATE_URL}/api/licenses/{lic_id}/review").json()
        if rev["status"] == "in_review":
            if rev["low_confidence_unconfirmed"]:
                c.post(f"{GATE_URL}/api/licenses/{lic_id}/confirm",
                       json={"fields": rev["low_confidence_unconfirmed"]})
            warns = [f"{i['code']}@{i['path']}" for i in rev["issues"] if i["severity"] != "error"]
            r = c.post(f"{GATE_URL}/api/licenses/{lic_id}/approve",
                       json={"acknowledge_warnings": warns})
            assert r.status_code == 200, r.text
            rev = c.get(f"{GATE_URL}/api/licenses/{lic_id}/review").json()
        if rev["status"] == "approved":
            r = c.post(f"{GATE_URL}/api/licenses/{lic_id}/activate", json={"mode": "enforce"})
            assert r.status_code == 200, r.text
            print(f"policy #{lic_id} activated in enforce mode")
        else:
            print(f"policy #{lic_id} status={rev['status']} mode={rev.get('activation_mode')}")

        tt_path = ROOT / ".env.tabletonight"
        existing_tt = dotenv_values(tt_path, interpolate=False) if tt_path.exists() else {}
        lines_to_add = []
        for env_name, team, service, priority in NEW_SERVICES:
            if existing_tt.get(env_name):
                print(f"key exists: {env_name} ({service})")
                continue
            kr = c.post(f"{GATE_URL}/api/keys", json={
                "team": team, "service": service, "env": "prod", "priority": priority,
            })
            assert kr.status_code == 201, kr.text
            lines_to_add.append(f"{env_name}={kr.json()['key']}")
            print(f"key issued: {env_name} ({service}, {priority})")

        if lines_to_add:
            cur = tt_path.read_text(encoding="utf-8") if tt_path.exists() else ""
            sep = "" if (not cur or cur.endswith("\n")) else "\n"
            tt_path.write_text(cur + sep + "\n".join(lines_to_add) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
