"""Sample geocoding helper with an intentional direct vendor call."""

import requests


def lookup_city(query: str) -> dict:
    # Intentional bug: bypasses LicenseGate proxy (should route through gate + X-LG-Key)
    resp = requests.get(
        "https://api.geoapify.com/v1/geocode/search",
        params={"text": query},
        timeout=5,
    )
    resp.raise_for_status()
    return resp.json()
