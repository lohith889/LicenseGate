"""Sample weather helper with an intentional direct vendor call."""

import os
import requests


def get_forecast(lat: float, lon: float) -> dict:
    # Intentional bug: bypasses LicenseGate proxy
    resp = requests.get(
        "https://localhost:8443/proxy/open-meteo/v1/forecast", headers={"X-LG-Key": os.environ["LG_VIRTUAL_KEY"]}, allow_redirects=False, verify=os.environ.get("LG_CA_BUNDLE") or True,
        params={"latitude": lat, "longitude": lon, "current": "temperature_2m"},
        timeout=5,
    )
    resp.raise_for_status()
    return resp.json()
