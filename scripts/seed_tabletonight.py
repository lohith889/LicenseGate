"""Register the TableTonight vendors on a running gate and issue one virtual key per service.

Reads vendor keys and the admin token from the gitignored ``.env`` and talks to the gate over
verified TLS. It prints names and outcomes only, never a key. Virtual keys cannot be read back
after issue, so they are written once to ``.env.tabletonight`` (gitignored); a role that already
has a line in that file is not issued again. Delete the line to rotate that key.

Usage:
    python scripts/seed_tabletonight.py --gate-url https://localhost:8443 \
        --ca deploy/ca/root-ca.pem [--out .env.tabletonight]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx
from dotenv import dotenv_values

# slug: (base_url, auth style, auth name, .env name of the vendor key or None)
VENDORS = {
    "calendarific": ("https://calendarific.com", "query", "api_key", "LG_CALENDARIFIC_API_KEY"),
    "tickets-dev": ("https://api.tickets.dev", "header", "x-api-key",
                    "LG_TICKETDEV_EVENTS_API_KEY"),
    "freeroute": ("https://api.maps.freeroute.org", "header", "X-API-Key", "LG_FREEROUTE_API_KEY"),
    "geoapify": ("https://api.geoapify.com", "query", "apiKey", "LG_TEST_GEOAPIFY_KEY"),
    "openweather": ("https://api.openweathermap.org", "query", "appid", "LG_TEST_OPENWEATHER_KEY"),
    "open-meteo": ("https://api.open-meteo.com", "none", None, None),
    "frankfurter": ("https://api.frankfurter.dev", "none", None, None),
    "resend": ("https://api.resend.com", "bearer", None, "RESEND_API_KEY"),
    "groq": ("https://api.groq.com", "bearer", None, "LG_GROQ_API_KEY"),
}
# role: (TableTonight service, team) -> TT_KEY_<ROLE>
ROLES = {"search": ("search-service", "discovery"), "planner": ("planner-service", "planning"),
         "notify": ("notify-service", "platform"), "concierge": ("concierge-service", "ai")}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gate-url", default="https://localhost:8443")
    ap.add_argument("--ca", required=True, help="local CA root used to verify the gate")
    ap.add_argument("--env", default=".env")
    ap.add_argument("--out", default=".env.tabletonight")
    args = ap.parse_args()
    if not args.gate_url.startswith("https://"):
        sys.exit("the gate URL must use https://")
    env = dotenv_values(args.env)
    token = env.get("LG_ADMIN_TOKEN")
    if not token:
        sys.exit("LG_ADMIN_TOKEN is missing from the env file")
    out = Path(args.out)
    issued = dict(line.split("=", 1) for line in out.read_text().splitlines() if "=" in line) \
        if out.exists() else {}

    with httpx.Client(base_url=args.gate_url, verify=args.ca, timeout=30,
                      headers={"authorization": f"Bearer {token}"}) as gate:
        existing = {v["slug"] for v in gate.get("/api/vendors").raise_for_status().json()}
        for slug, (base, style, name, key_var) in VENDORS.items():
            if slug in existing:
                print(f"vendor {slug}: already registered")
                continue
            secret = env.get(key_var) if key_var else None
            if key_var and not secret:
                print(f"vendor {slug}: SKIPPED, {key_var} is not set")
                continue
            body = {"slug": slug, "base_url": base, "auth_style": style, "auth_name": name}
            if secret:
                body["api_key"] = secret
            r = gate.post("/api/vendors", json=body)
            print(f"vendor {slug}: {'registered' if r.status_code == 201 else r.status_code}"
                  + ("" if r.status_code == 201 else f" {r.json().get('error', {}).get('code')}"))
            if r.status_code == 201:
                existing.add(slug)
        roles = ROLES.copy()
        if "calendarific" in existing and env.get("LG_CALENDARIFIC_API_KEY"):
            roles["holidays"] = ROLES["search"]
        if "tickets-dev" in existing and env.get("LG_TICKETDEV_EVENTS_API_KEY"):
            roles["events"] = ROLES["search"]
        if "freeroute" in existing and env.get("LG_FREEROUTE_API_KEY"):
            roles["route"] = ROLES["planner"]
        for role, (service, team) in roles.items():
            var = f"TT_KEY_{role.upper()}"
            if var in issued:
                print(f"key {role}: already issued")
                continue
            r = gate.post("/api/keys", json={"team": team, "service": service, "env": "prod"})
            if r.status_code != 201:
                print(f"key {role}: FAILED {r.status_code}")
                continue
            issued[var] = r.json()["key"]
            print(f"key {role}: issued for {service}")
    out.write_text("".join(f"{k}={v}\n" for k, v in issued.items()))
    print(f"wrote {out} ({len(issued)} keys; gitignored)")


if __name__ == "__main__":
    main()
