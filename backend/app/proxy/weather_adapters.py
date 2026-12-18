"""Failover adapter: OpenWeather Current Weather (primary) to Open-Meteo (backup).

The caller asked OpenWeather ``/data/2.5/weather`` with ``lat``, ``lon`` and ``units=metric``.
The backup is asked the equivalent Open-Meteo question and its answer is mapped to the fields of
OpenWeather's answer that the two services both provide: ``main.temp``, ``main.humidity`` and
``wind.speed`` (metres per second), plus ``coord``. Everything else OpenWeather returns (weather
description, pressure, clouds, sunrise and sunset) has no counterpart here and is left out, so a
caller must treat those fields as optional. Only metric units are supported; any other request is
refused so the primary serves it.
"""

from __future__ import annotations

import json
from typing import Literal

from pydantic import BaseModel, FiniteFloat

from app.proxy.adapters import AdapterRegistry, FailoverAdapter, Query

PRIMARY = "openweather"
BACKUP = "open-meteo"
CURRENT_FIELDS = "temperature_2m,relative_humidity_2m,wind_speed_10m"


class _Current(BaseModel):
    temperature_2m: FiniteFloat
    relative_humidity_2m: FiniteFloat | None = None
    wind_speed_10m: FiniteFloat | None = None


class _Units(BaseModel):
    temperature_2m: Literal["°C"]
    wind_speed_10m: Literal["m/s"] | None = None


class _Forecast(BaseModel):
    latitude: FiniteFloat
    longitude: FiniteFloat
    current: _Current
    current_units: _Units


def current_weather_request(path: str, query: Query) -> tuple[str, Query]:
    params = dict(query)
    if path.strip("/") != "data/2.5/weather" or params.get("units") != "metric":
        raise ValueError("only OpenWeather current weather in metric units can fail over")
    return "/v1/forecast", [
        ("latitude", params["lat"]), ("longitude", params["lon"]), ("current", CURRENT_FIELDS),
        ("temperature_unit", "celsius"), ("wind_speed_unit", "ms")]


def current_weather_response(body: bytes) -> bytes:
    forecast = _Forecast.model_validate_json(body)
    main: dict[str, float] = {"temp": forecast.current.temperature_2m}
    if forecast.current.relative_humidity_2m is not None:
        main["humidity"] = forecast.current.relative_humidity_2m
    out: dict[str, object] = {
        "coord": {"lat": forecast.latitude, "lon": forecast.longitude}, "main": main}
    if forecast.current.wind_speed_10m is not None:
        out["wind"] = {"speed": forecast.current.wind_speed_10m}
    return json.dumps(out).encode()


def register_builtin(adapters: AdapterRegistry) -> None:
    adapters.register(PRIMARY, BACKUP,
                      FailoverAdapter(current_weather_request, current_weather_response))
