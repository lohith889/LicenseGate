"""Sample geocoding helper with an intentional direct vendor call."""

import os
import requests


def lookup_city(query: str) -> dict:
    # Intentional bug: bypasses LicenseGate proxy (should route through gate + X-LG-Key)
    resp = requests.get(
        "https://localhost:8443/proxy/geoapify/v1/geocode/search", headers={"X-LG-Key": os.environ["LG_VIRTUAL_KEY"]}, allow_redirects=False, verify=os.environ.get("LG_CA_BUNDLE") or True,
        params={"text": query},
        timeout=5,
    )
    resp.raise_for_status()
    return resp.json()
