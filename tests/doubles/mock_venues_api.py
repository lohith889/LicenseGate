"""Standalone mock external vendor API with a hardcoded daily quota (20 req/day, $0.05/call).

Runs over HTTPS using the local CA certificate so LicenseGate's real proxy verifies TLS with
``verify=True`` and ``ca_bundle: deploy/ca/root-ca.pem`` (zero TLS downgrades).

Behavior:
  - Calls 1..20:   HTTP 200 with real ``X-RateLimit-*`` headers and venue data.
  - Calls 21..24:  HTTP 200 with ``X-Mock-Overage: true`` ($0.05/call overage billing simulation).
  - Calls 25+:     HTTP 429 ``rate_limit_exceeded``.
  - ``GET /v2/venues`` returns ``Cache-Control: public, max-age=60`` so legal caching works.
  - ``GET /__stats`` and ``POST /__reset`` inspect/reset the mock counter for demo rehearsals.

Start:
  .venv\\Scripts\\python -m tests.doubles.mock_venues_api \\
      --cert deploy/ca/gate.lg.localhost.pem --key deploy/ca/gate.lg.localhost-key.pem --port 8899
"""

from __future__ import annotations

import argparse
import threading
from datetime import UTC, datetime, timedelta
from typing import Any

import uvicorn
from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse

HARD_BASE_LIMIT = 20
HARD_OVERAGE_CEIL = 24
UNIT_COST_USD = 0.05


def _reset_epoch() -> int:
    now = datetime.now(UTC)
    tomorrow = (now + timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
    return int(tomorrow.timestamp())


def create_mock_venues_app() -> FastAPI:
    app = FastAPI(title="Peak Venues External API (Demo Double)")
    lock = threading.Lock()
    state: dict[str, Any] = {"hits": 0, "overage_hits": 0, "rejected_429": 0}

    def _next_headers(cacheable: bool = False) -> tuple[int, dict[str, str]]:
        with lock:
            state["hits"] += 1
            n = state["hits"]
            remaining = max(0, HARD_BASE_LIMIT - n)
            hdrs = {
                "X-RateLimit-Limit": str(HARD_BASE_LIMIT),
                "X-RateLimit-Remaining": str(remaining),
                "X-RateLimit-Reset": str(_reset_epoch()),
                "X-Mock-Unit-Cost-USD": f"{UNIT_COST_USD:.2f}",
            }
            if cacheable:
                hdrs["Cache-Control"] = "public, max-age=60"
            if n > HARD_OVERAGE_CEIL:
                state["rejected_429"] += 1
                return n, hdrs
            if n > HARD_BASE_LIMIT:
                state["overage_hits"] += 1
                hdrs["X-Mock-Overage"] = "true"
            return n, hdrs

    def _respond(payload: dict[str, Any], *, cacheable: bool = False) -> Response:
        n, hdrs = _next_headers(cacheable=cacheable)
        if n > HARD_OVERAGE_CEIL:
            return JSONResponse(
                {"error": {"code": "rate_limit_exceeded",
                           "message": f"Mock vendor daily cap exceeded ({n}/{HARD_OVERAGE_CEIL})"}},
                status_code=429, headers=hdrs,
            )
        return JSONResponse({**payload, "upstream_call_number": n,
                             "unit_cost_usd": UNIT_COST_USD}, status_code=200, headers=hdrs)

    @app.get("/healthz")
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/v2/venues")
    def venues(q: str = "nyc-jazz") -> Response:
        return _respond({"query": q, "venues": [
            {"name": "Blue Note Jazz Club", "area": "Greenwich Village"},
            {"name": "Smalls Jazz Club", "area": "West Village"},
            {"name": "Village Vanguard", "area": "Greenwich Village"},
        ]}, cacheable=True)

    @app.get("/v2/trends")
    def trends() -> Response:
        return _respond({"trending": ["SoHo Wine Bars", "Chelsea Rooftops"]})

    @app.get("/v2/widget/venues")
    def widget_venues() -> Response:
        return _respond({"featured": ["Blue Note Jazz Club", "Minton's Playhouse"]})

    @app.post("/v2/holds")
    def create_hold() -> Response:
        return _respond({"hold": "confirmed", "expires_in_seconds": 600})

    @app.get("/__stats")
    def stats() -> dict[str, Any]:
        with lock:
            return {
                **state,
                "base_limit": HARD_BASE_LIMIT,
                "overage_ceiling": HARD_OVERAGE_CEIL,
                "unit_cost_usd": UNIT_COST_USD,
                "billed_usd": round(state["overage_hits"] * UNIT_COST_USD, 2),
            }

    @app.post("/__reset")
    def reset() -> dict[str, Any]:
        with lock:
            state["hits"] = 0
            state["overage_hits"] = 0
            state["rejected_429"] = 0
            return {**state, "base_limit": HARD_BASE_LIMIT}

    return app


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8899)
    args = parser.parse_args()
    uvicorn.run(create_mock_venues_app(), host=args.host, port=args.port,
                ssl_certfile=args.cert, ssl_keyfile=args.key)


if __name__ == "__main__":
    main()
