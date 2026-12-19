"""Sample weather helper with an intentional direct vendor call."""

import requests


def get_forecast(lat: float, lon: float) -> dict:
    # Intentional bug: bypasses LicenseGate proxy
    resp = requests.get(
        "https://api.open-meteo.com/v1/forecast",
        params={"latitude": lat, "longitude": lon, "current": "temperature_2m"},
        timeout=5,
    )
    resp.raise_for_status()
    return resp.json()
