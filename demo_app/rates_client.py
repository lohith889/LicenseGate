"""Sample currency helper with an intentional deprecated v1 endpoint."""

import requests


def usd_to_eur() -> dict:
    # Intentional bug: deprecated v1 endpoint and direct vendor call
    resp = requests.get(
        "https://api.frankfurter.dev/v1/latest",
        params={"from": "USD", "to": "EUR"},
        timeout=5,
    )
    resp.raise_for_status()
    return resp.json()
