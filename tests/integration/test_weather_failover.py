"""Two real calls through an isolated gate. Only metric current temperature is covered."""

import os
from typing import Any, Literal

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from pydantic import BaseModel, FiniteFloat

from app.proxy.adapters import FailoverAdapter, Query
from tests.conftest import make_helpers
from tests.unit.test_enforcement_proxy import policy_doc

PRIMARY = "https://api.openweathermap.org"
BACKUP = "https://api.open-meteo.com"


class Temperature(BaseModel):
    temp: FiniteFloat


class Weather(BaseModel):
    main: Temperature


class Current(BaseModel):
    temperature_2m: FiniteFloat


class Units(BaseModel):
    temperature_2m: Literal["°C"]


class Forecast(BaseModel):
    current: Current
    current_units: Units


def forecast_request(path: str, query: Query) -> tuple[str, Query]:
    params = dict(query)
    assert path.strip("/") == "data/2.5/weather" and params["units"] == "metric"
    return "/v1/forecast", [("latitude", params["lat"]), ("longitude", params["lon"]),
                            ("current", "temperature_2m"), ("temperature_unit", "celsius")]


def normalize(body: bytes) -> bytes:
    forecast = Forecast.model_validate_json(body)
    value = Weather(main=Temperature(temp=forecast.current.temperature_2m))
    return value.model_dump_json().encode()


@pytest.mark.network
def test_live_weather_failover(real_client: TestClient, admin: dict[str, str],
                               register: Any) -> None:
    name = "LG_TEST_OPENWEATHER_KEY"
    secret = os.getenv(name) or dotenv_values(".env", interpolate=False).get(name)
    if not secret:
        pytest.skip("OpenWeather test credential unavailable")
    lg = make_helpers(real_client, admin)
    register(real_client, slug="openweather", base_url=PRIMARY, auth_style="query",
             auth_name="appid", api_key=secret)
    lg.vendor("open-meteo", BACKUP)
    real_client.app.state.lg.adapters.register(
        "openweather", "open-meteo", FailoverAdapter(forecast_request, normalize))
    # Test budgets only. Switch after one primary call to conserve live quota.
    billing = {"meter": "requests", "daily_quota": 2, "hard_cap": True}
    lg.activate(policy_doc("open-meteo", BACKUP, billing=billing))
    lg.activate(policy_doc("openweather", PRIMARY, billing=billing, enforcement_rules=[
        {"when": "quota_pct >= 50", "action": "failover",
         "params": {"target_vendor": "open-meteo"}}]))
    key = lg.key()
    statuses = []
    for expected in (None, "open-meteo"):
        response = lg.call(key, "/data/2.5/weather", vendor="openweather",
                           params={"lat": "40.71", "lon": "-74.01", "units": "metric"})
        statuses.append(response.status_code)
        assert response.headers.get("x-lg-failover") == expected
        if response.status_code == 200:
            Weather.model_validate_json(response.content)
    for slug in ("openweather", "open-meteo"):
        meter = real_client.get(f"/api/meters/{slug}", headers=admin)
        assert meter.json()["daily_used"] == 1
    assert statuses == [200, 200]
