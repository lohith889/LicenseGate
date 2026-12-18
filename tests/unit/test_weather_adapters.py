"""OpenWeather to Open-Meteo adapter: mapping rules and the proxy's handling of bad cases.

The JSON below is a shape fixture written from Open-Meteo's documented response format, used only
to test the mapping. The live call with real responses is in tests/integration.
"""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.proxy.weather_adapters import current_weather_request, current_weather_response
from tests.unit.test_enforcement_proxy import policy_doc

OM = {"latitude": 40.7, "longitude": -74.0, "current_units": {
    "temperature_2m": "°C", "wind_speed_10m": "m/s"},
    "current": {"temperature_2m": 21.5, "relative_humidity_2m": 55, "wind_speed_10m": 3.2}}


def test_request_and_response_mapping() -> None:
    path, query = current_weather_request(
        "/data/2.5/weather", [("lat", "40.71"), ("lon", "-74.01"), ("units", "metric"),
                              ("appid", "x")])
    assert path == "/v1/forecast"
    assert dict(query) == {"latitude": "40.71", "longitude": "-74.01",
                           "current": "temperature_2m,relative_humidity_2m,wind_speed_10m",
                           "temperature_unit": "celsius", "wind_speed_unit": "ms"}
    out = json.loads(current_weather_response(json.dumps(OM).encode()))
    assert out == {"coord": {"lat": 40.7, "lon": -74.0},
                   "main": {"temp": 21.5, "humidity": 55}, "wind": {"speed": 3.2}}


@pytest.mark.parametrize("path,units", [("/data/2.5/forecast", "metric"),
                                        ("/data/2.5/weather", "imperial"),
                                        ("/data/2.5/weather", None)])
def test_unsupported_requests_are_refused(path: str, units: str | None) -> None:
    query = [("lat", "1"), ("lon", "2")] + ([("units", units)] if units else [])
    with pytest.raises(ValueError):
        current_weather_request(path, query)


def test_wrong_units_or_shape_is_rejected() -> None:
    bad = {**OM, "current_units": {"temperature_2m": "°F"}}
    with pytest.raises(ValueError):
        current_weather_response(json.dumps(bad).encode())
    with pytest.raises(ValueError):
        current_weather_response(b'{"unexpected": true}')


def _setup(lg: Any) -> str:
    primary, backup = "https://api.openweathermap.org", "https://api.open-meteo.com"
    lg.vendor("openweather", primary)
    lg.vendor("open-meteo", backup)
    lg.activate(policy_doc("open-meteo", backup))
    lg.activate(policy_doc("openweather", primary, enforcement_rules=[
        {"when": "quota_pct >= 0", "action": "failover",
         "params": {"target_vendor": "open-meteo"}}]))
    return str(lg.key())


def test_unsupported_request_is_served_by_the_primary(lg: Any, client_with_double: Any,
                                                      admin: dict[str, str]) -> None:
    key = _setup(lg)
    r = lg.call(key, "/data/2.5/forecast", vendor="openweather",
                params={"lat": "1", "lon": "2", "units": "metric"})
    assert r.status_code == 200 and "x-lg-failover" not in r.headers
    findings = client_with_double.get("/api/findings", headers=admin).json()
    assert any(f["rule_id"] == "FAILOVER_UNSUPPORTED_REQUEST" for f in findings)


def test_unmappable_backup_answer_is_an_error_not_a_crash(lg: Any, client_with_double: Any,
                                                          admin: dict[str, str]) -> None:
    key = _setup(lg)
    r = lg.call(key, "/data/2.5/weather", vendor="openweather",
                params={"lat": "1", "lon": "2", "units": "metric"})
    assert r.status_code == 502 and r.json()["error"]["code"] == "LG_FAILOVER_RESPONSE"
    findings = client_with_double.get("/api/findings", headers=admin).json()
    assert any(f["rule_id"] == "FAILOVER_RESPONSE_UNMAPPED" for f in findings)
