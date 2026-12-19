# demo_app

Standalone sample codebase used to demonstrate LicenseGate static scanning (`lg scan`),
direct-call patching (`--apply`), and PR baseline gating without touching any other
files in the repository.

Intentional bugs included for scanning:
- `geo_lookup.py`: direct `requests.get` call to `api.geoapify.com` bypassing LicenseGate.
- `weather_client.py`: direct `requests.get` call to `api.open-meteo.com` bypassing LicenseGate.
- `rates_client.py`: deprecated `api.frankfurter.dev/v1/latest` endpoint usage.
