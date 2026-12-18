"""Run TableTonight: ``python -m apps.tabletonight.main`` (reads TT_* variables).

TT_GATE_URL       https URL of the gate, for example https://gate.lg.localhost:8443
TT_CA_BUNDLE      local CA root (root-ca.pem) so the gate certificate is verified
TT_CLIENT_CERT / TT_CLIENT_KEY   this service's mTLS certificate and key (optional)
TT_KEY_SEARCH, TT_KEY_PLANNER, TT_KEY_NOTIFY, TT_KEY_CONCIERGE   virtual keys, one per service
TT_KEY_EVENTS     search-service virtual key for Tickets.dev
TT_KEY_ROUTE      planner-service virtual key for FreeRoute
These are LicenseGate virtual keys, never vendor keys.
"""

from __future__ import annotations

import os
import sys

import uvicorn
from fastapi import FastAPI

from apps.tabletonight.app import create_app
from apps.tabletonight.gate import GateClient

ROLES = ("search", "planner", "notify", "concierge", "events", "route", "holidays")


def build() -> FastAPI:
    from dotenv import load_dotenv

    load_dotenv(".env.tabletonight", interpolate=False)
    url = os.environ.get("TT_GATE_URL")
    if not url:
        sys.exit("TT_GATE_URL is required")
    keys = {r: v for r in ROLES if (v := os.environ.get(f"TT_KEY_{r.upper()}"))}
    cert, key = os.environ.get("TT_CLIENT_CERT"), os.environ.get("TT_CLIENT_KEY")
    gate = GateClient(url, keys, ca_bundle=os.environ.get("TT_CA_BUNDLE"),
                      client_cert=(cert, key) if cert and key else None)
    return create_app(gate)


if __name__ == "__main__":
    uvicorn.run(build(), host="127.0.0.1", port=int(os.environ.get("TT_PORT", "8000")))
