"""TableTonight web API. Sections fail independently: one vendor being out never hides the rest."""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from datetime import date as CalendarDate
from pathlib import Path
from typing import Any

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, ValidationError

from apps.tabletonight.gate import GateClient, GateResult

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")


class ExchangeRate(BaseModel):
    date: CalendarDate
    base: str
    quote: str
    rate: float = Field(gt=0, allow_inf_nan=False, strict=True)


class HolidayDate(BaseModel):
    iso: str


class Holiday(BaseModel):
    name: str = Field(min_length=1)
    date: HolidayDate


class HolidayList(BaseModel):
    holidays: list[Holiday]


class CalendarResult(BaseModel):
    response: HolidayList


def holidays(gate: GateClient, day: CalendarDate | None, country: Any) -> dict[str, Any]:
    if day is None:
        return {"status": "not_requested"}
    if not gate.configured("holidays"):
        return {"status": "not_configured"}
    if not isinstance(country, str) or not re.fullmatch("[a-zA-Z]{2}", country):
        return {"status": "skipped", "reason": "no country code"}
    result = gate.call("holidays", "calendarific", "api/v2/holidays", params={
        "country": country.upper(), "year": day.year, "month": day.month, "day": day.day,
        "type": "national"})
    if not result.ok:
        return section(result)
    try:
        items = CalendarResult.model_validate(result.data).response.holidays
        names = [h.name for h in items if CalendarDate.fromisoformat(h.date.iso) == day]
    except ValueError:
        return {"status": "error", "code": "INVALID_HOLIDAYS"}
    return section(result, lambda _: {"is_national_holiday": bool(names), "names": names})


class Point(BaseModel):
    lon: float = Field(ge=-180, le=180)
    lat: float = Field(ge=-90, le=90)


class Matrix(BaseModel):
    durations: list[list[float | None]] = Field(min_length=2, max_length=11)


def walking_times(gate: GateClient, place: dict[str, Any],
                  restaurants: dict[str, Any]) -> dict[str, Any]:
    if not gate.configured("route"):
        return {"status": "not_configured"}
    locations: list[list[float]] = []
    indices = []
    rows = restaurants.get("data", [])
    for index, item in enumerate([place, *rows[:10]]):
        try:
            point = Point.model_validate(item)
        except ValidationError:
            if index == 0:
                return {"status": "error", "code": "INVALID_ORIGIN"}
            continue
        locations.append([point.lon, point.lat])
        if index:
            indices.append(index - 1)
    if not indices:
        return {"status": "not_requested"}
    result = gate.call("route", "freeroute", "v1/matrix/foot-walking", method="POST", json={
        "locations": locations, "metrics": ["duration"]})
    if not result.ok:
        return section(result)
    try:
        matrix = Matrix.model_validate(result.data, strict=True).durations
        if len(matrix) != len(locations) or any(len(row) != len(locations) for row in matrix):
            raise ValueError
        times = matrix[0][1:]
        seconds: list[float | None] = [None] * len(rows)
        for i, value in zip(indices, times, strict=True):
            if value is not None and not 0 <= value < float("inf"):
                raise ValueError
            seconds[i] = value
    except ValueError:
        return {"status": "error", "code": "INVALID_MATRIX"}
    return section(result, lambda _: {"origin": "location", "walking_seconds": seconds})


def scrub(text: str) -> str:
    """Remove emails and phone numbers before text goes to the AI vendor."""
    return PHONE.sub("[phone]", EMAIL.sub("[email]", text))


def section(result: GateResult, shape: Any = None) -> dict[str, Any]:
    if result.code == "NOT_CONFIGURED":
        return {"status": "not_configured"}
    if not result.ok:
        return {"status": "error", "code": result.code}
    out: dict[str, Any] = {"status": "ok", "data": shape(result.data) if shape else result.data}
    if result.failover:
        out["served_by"] = result.failover
    if result.cache:
        out["cache"] = result.cache
    return out


class Reservation(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    email: str = Field(max_length=254, pattern=r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
    restaurant: str = Field(min_length=1, max_length=120)
    party: int = Field(ge=1, le=20)
    time: str = Field(min_length=1, max_length=40)


class Ask(BaseModel):
    message: str = Field(min_length=1, max_length=1000)
    city: str = "New York City"


def create_app(gate: GateClient, *, mail_from: str = "TableTonight <onboarding@resend.dev>",
               ai_model: str = "openai/gpt-oss-120b") -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        try:
            yield
        finally:
            gate.close()

    app = FastAPI(title="TableTonight", lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")
    reservations: list[dict[str, Any]] = []

    @app.get("/", response_class=FileResponse)
    def home() -> FileResponse:
        return FileResponse(Path(__file__).parent / "static" / "index.html")

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/plan")
    def plan(city: str = "New York City", date: CalendarDate | None = None) -> dict[str, Any]:
        geo = gate.call("search", "geoapify", "v1/geocode/search",
                        params={"text": city, "limit": 1})
        features = geo.data.get("features") if geo.ok and isinstance(geo.data, dict) else None
        place = features[0]["properties"] if features else None
        out: dict[str, Any] = {"city": city, "date": date,
                               "location": section(geo, lambda d: place)}
        if place is None:
            if geo.ok:
                out["location"] = {"status": "error", "code": "LOCATION_NOT_FOUND"}
            for name in ("restaurants", "weather", "events", "route", "holidays"):
                out[name] = {"status": "skipped", "reason": "no location"}
            return out
        lat, lon = place["lat"], place["lon"]
        out["restaurants"] = section(gate.call(
            "search", "geoapify", "v2/places", params={
                "categories": "catering.restaurant", "filter": f"circle:{lon},{lat},3000",
                "bias": f"proximity:{lon},{lat}", "limit": 10}),
            lambda d: [f["properties"] for f in d.get("features", [])])
        out["weather"] = section(gate.call(
            "planner", "openweather", "data/2.5/weather",
            params={"lat": lat, "lon": lon, "units": "metric"}))
        event_params = {"query": "New York" if city == "New York City" else city, "pageSize": 10}
        if date:
            event_params.update({"from": date.isoformat(), "to": date.isoformat()})
        out["holidays"] = holidays(gate, date, place.get("country_code"))
        out["events"] = section(gate.call(
            "events", "tickets-dev", "v1/events", params=event_params))
        out["route"] = walking_times(gate, place, out["restaurants"])
        out["attribution"] = ["Geoapify © OpenStreetMap contributors"]
        if out["holidays"]["status"] == "ok":
            out["attribution"].append("Holiday data by Calendarific (https://calendarific.com)")
        if out["route"]["status"] == "ok":
            out["attribution"].append(
                "© FreeRoute | © OpenStreetMap contributors")
        if out["weather"].get("served_by") == "open-meteo":
            out["attribution"].append("Weather data by Open-Meteo.com (CC BY 4.0)")
        elif out["weather"]["status"] == "ok":  # OpenWeather served it (attribution is mandatory)
            out["attribution"].append("Weather data by OpenWeather (https://openweathermap.org)")
        return out

    @app.get("/api/currency")
    def currency(to: str = "EUR") -> dict[str, Any]:
        symbol = to.upper()
        if not re.fullmatch(r"[A-Z]{3}", symbol):
            return {"status": "error", "code": "BAD_CURRENCY"}
        result = gate.call("planner", "frankfurter", "v2/rates",
                           params={"base": "USD", "quotes": symbol, "providers": "ecb"})
        if not result.ok:
            return section(result)
        try:
            if not isinstance(result.data, list) or len(result.data) != 1:
                raise ValueError
            row = ExchangeRate.model_validate(result.data[0])
            if row.base != "USD" or row.quote != symbol:
                raise ValueError
        except ValueError:
            return {"status": "error", "code": "INVALID_RATE"}
        return section(result, lambda _: {"amount": 1.0, "base": row.base,
                                          "date": row.date.isoformat(),
                                          "rates": {symbol: row.rate}})

    @app.post("/api/reserve")
    def reserve(body: Reservation) -> dict[str, Any]:
        record = {"id": len(reservations) + 1, **body.model_dump(),
                  "created_at": datetime.now(UTC).isoformat()}
        text = (f"Hello {body.name}, your table for {body.party} at {body.restaurant} "
                f"({body.time}) is requested. Reservation {record['id']}.")
        mail = gate.call("notify", "resend", "emails", method="POST", json={
            "from": mail_from, "to": [body.email],
            "subject": f"TableTonight: {body.restaurant}", "text": text})
        record["confirmation"] = section(mail)
        reservations.append({k: v for k, v in record.items() if k != "email"})
        return record

    @app.post("/api/concierge")
    def concierge(body: Ask) -> dict[str, Any]:
        message = scrub(body.message)
        result = gate.call("concierge", "groq", "openai/v1/chat/completions", method="POST", json={
            "model": ai_model, "max_tokens": 500, "messages": [
                {"role": "system", "content": f"You plan evenings in {body.city}. "
                                              "Be brief. Do not invent venue names or prices."},
                {"role": "user", "content": message}]})
        return {"pii_removed": message != body.message,
                **section(result, lambda d: d["choices"][0]["message"]["content"])}

    @app.post("/api/peak-search")
    def peak_search() -> dict[str, Any]:
        """Fire 4 real TableTonight service calls through the LicenseGate proxy."""
        if not gate.configured("search"):
            return {"status": "not_configured"}
        calls = [
            ("analytics-batch", "batch", "GET", "v2/trends", None),
            ("partner-widget", "widget", "GET", "v2/widget/venues", None),
            ("search-service", "search", "GET", "v2/venues", {"q": "nyc-jazz"}),
            ("booking-service", "booking", "POST", "v2/holds", None),
        ]
        results = []
        venues: list[str] = []
        for service, role, method, path, params in calls:
            res = gate.call(role, "venue-burst", path, method=method, params=params)
            if res.ok and isinstance(res.data, dict) and isinstance(res.data.get("venues"), list):
                venues = [v.get("name", "") for v in res.data["venues"] if isinstance(v, dict)]
            results.append({
                "service": service,
                "status": res.status,
                "ok": res.ok,
                "cache": res.cache,
                "code": res.code,
            })
        return {"status": "ok", "venues": venues, "calls": results}

    return app
