"""Sample currency helper with an intentional deprecated v1 endpoint."""

import os
import requests


def usd_to_eur() -> dict:
    # Intentional bug: deprecated v1 endpoint and direct vendor call
    resp = requests.get(
        "https://localhost:8443/proxy/frankfurter/v1/latest", headers={"X-LG-Key": os.environ["LG_VIRTUAL_KEY"]}, allow_redirects=False, verify=os.environ.get("LG_CA_BUNDLE") or True,
        params={"from": "USD", "to": "EUR"},
        timeout=5,
    )
    resp.raise_for_status()
    return resp.json()
