"""Two real calls through an isolated gate. Only metric current temperature is covered."""

import os
from typing import Any

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient
from pydantic import BaseModel, FiniteFloat

from tests.conftest import make_helpers
from tests.unit.test_enforcement_proxy import policy_doc

PRIMARY = "https://api.openweathermap.org"
BACKUP = "https://api.open-meteo.com"


class Temperature(BaseModel):
    temp: FiniteFloat


class Weather(BaseModel):
    main: Temperature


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
