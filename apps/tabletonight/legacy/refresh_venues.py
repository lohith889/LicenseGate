"""PLANTED LEGACY SCRIPT for the Phase 6 scanner demo. It is deliberately wrong.

It calls Geoapify directly, with a vendor key read from its own .env, so it bypasses the
LicenseGate proxy. The key below is an obviously fake placeholder, not a real credential.
It must never be run. The scanner only parses it; nothing here executes it.
"""

import os

import requests

GEOAPIFY_KEY = os.environ.get("GEOAPIFY_API_KEY", "FAKE-PLACEHOLDER-NOT-A-REAL-KEY")


def refresh(city: str) -> list[dict]:
    url = "https://api.geoapify.com/v2/places"
    reply = requests.get(url, params={"categories": "catering.restaurant", "text": city,
                                      "apiKey": GEOAPIFY_KEY}, timeout=10)
    return reply.json().get("features", [])
