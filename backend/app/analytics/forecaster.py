"""Constant-rate request projections from a single UTC quota window."""
from math import sqrt
from typing import Literal

from pydantic import BaseModel

from app.proxy.meters import MeterState


class Forecast(BaseModel):
    status: Literal["unsupported", "insufficient_history", "reset_first", "projected", "exhausted"]
    samples: int = 0
    days_to_limit: float | None = None
    earliest_days: float | None = None
    latest_days: float | None = None
    requests_per_day: float | None = None


def forecast(state: MeterState, quota: int | None, window: str | None) -> Forecast:
    if not quota or window not in {"day", "month"}:
        return Forecast(status="unsupported")
    daily = window == "day"
    count = state.daily_used if daily else state.monthly_used
    first = state.day_first if daily else state.month_first
    reset = state.seconds_to_day_reset if daily else state.seconds_to_month_reset
    if count >= quota:
        return Forecast(status="exhausted", samples=count, days_to_limit=0,
                        earliest_days=0, latest_days=0)
    if first is None or count < 6 or state.now - first < 60:
        return Forecast(status="insufficient_history", samples=count)
    rate = (count - 1) / (state.now - first)
    seconds = (quota - count) / rate
    # Sensitivity range under faster and slower rates, not a calibrated probability.
    spread = 2 / sqrt(count - 1)
    early, late = seconds / (1 + spread), seconds / (1 - spread)
    return Forecast(status="projected" if seconds < reset else "reset_first",
                    samples=count, requests_per_day=rate * 86400,
                    days_to_limit=seconds / 86400 if seconds < reset else None,
                    earliest_days=early / 86400 if early < reset else None,
                    latest_days=late / 86400 if late < reset else None)
