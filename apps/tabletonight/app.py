"""TableTonight web API. Sections fail independently: one vendor being out never hides the rest."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from fastapi import FastAPI
from pydantic import BaseModel, Field

from apps.tabletonight.gate import GateClient, GateResult

EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")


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
    app = FastAPI(title="TableTonight")
    reservations: list[dict[str, Any]] = []

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/plan")
    def plan(city: str = "New York City", date: str | None = None) -> dict[str, Any]:
        geo = gate.call("search", "geoapify", "v1/geocode/search",
                        params={"text": city, "limit": 1})
        features = geo.data.get("features") if geo.ok and isinstance(geo.data, dict) else None
        place = features[0]["properties"] if features else None
        out: dict[str, Any] = {"city": city, "date": date,
                               "location": section(geo, lambda d: place)}
        if place is None:
            if geo.ok:
                out["location"] = {"status": "error", "code": "LOCATION_NOT_FOUND"}
            for name in ("restaurants", "weather", "events", "route"):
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
        out["events"] = section(gate.call(
            "events", "ticketmaster", "discovery/v2/events.json",
            params={"city": city, "size": 10, **({"startDateTime": f"{date}T00:00:00Z"} if date
                                                 else {})}))
        out["route"] = {"status": "not_configured"} if not gate.configured("route") else \
            {"status": "not_requested"}  # travel time (OpenRouteService) is not built yet
        out["attribution"] = ["Geoapify © OpenStreetMap contributors"]
        if out["weather"].get("served_by") == "open-meteo":
            out["attribution"].append("Weather data by Open-Meteo.com (CC BY 4.0)")
        return out

    @app.get("/api/currency")
    def currency(to: str = "EUR") -> dict[str, Any]:
        symbol = to.upper()
        if not re.fullmatch(r"[A-Z]{3}", symbol):
            return {"status": "error", "code": "BAD_CURRENCY"}
        return section(gate.call("planner", "frankfurter", "v1/latest",
                                 params={"base": "USD", "symbols": symbol}))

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

    return app
