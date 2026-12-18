"""Usage meters read by the decision engine (PLAN.md 3.2 step 4).

This is the in-memory store: one process, no Redis. ``MeterStore`` is the interface the proxy
uses, so a Redis-backed store can replace it without touching the engine. Counters are per vendor.
Only requests that are actually sent to a vendor are counted; refusals and cache hits are not.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta


@dataclass(frozen=True)
class MeterState:
    """What the engine may know about usage. Plain numbers, so decisions are replayable."""

    now: float
    daily_used: int = 0
    monthly_used: int = 0
    minute_used: int = 0
    burst_used: int = 0
    spend_usd: float = 0.0
    tokens_used: int = 0
    upstream_429_rate: float = 0.0
    seconds_to_day_reset: int = 0
    seconds_to_month_reset: int = 0
    minute_retry_after: int = 1
    burst_retry_after: int = 1
    day_first: float | None = None
    month_first: float | None = None


def _seconds_until(now: float, moment: datetime) -> int:
    return max(1, int(moment.timestamp() - now) + 1)


def _next_day(now: float) -> datetime:
    t = datetime.fromtimestamp(now, UTC)
    return datetime(t.year, t.month, t.day, tzinfo=UTC) + timedelta(days=1)


def _next_month(now: float) -> datetime:
    t = datetime.fromtimestamp(now, UTC)
    year, month = (t.year + 1, 1) if t.month == 12 else (t.year, t.month + 1)
    return datetime(year, month, 1, tzinfo=UTC)


class MeterStore:
    """Thread-safe counters. ``lock`` lets a caller read and record as one step."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self.lock = threading.RLock()
        self._day: dict[str, tuple[str, int]] = {}
        self._month: dict[str, tuple[str, int]] = {}
        self._day_first: dict[str, float] = {}
        self._month_first: dict[str, float] = {}
        self._spend: dict[str, tuple[str, float, int]] = {}
        self._events: dict[str, deque[float]] = {}
        self._upstream: dict[str, deque[tuple[float, bool]]] = {}

    def now(self) -> float:
        return self._clock()

    @staticmethod
    def _day_key(now: float) -> str:
        return datetime.fromtimestamp(now, UTC).strftime("%Y-%m-%d")

    @staticmethod
    def _month_key(now: float) -> str:
        return datetime.fromtimestamp(now, UTC).strftime("%Y-%m")

    def snapshot(self, vendor: str, burst_window_seconds: int = 1) -> MeterState:
        with self.lock:
            now = self._clock()
            day_key, month_key = self._day_key(now), self._month_key(now)
            day = self._day.get(vendor)
            month = self._month.get(vendor)
            spend = self._spend.get(vendor)
            events = self._events.setdefault(vendor, deque())
            while events and events[0] <= now - 60:
                events.popleft()
            in_window = 0
            oldest_in_window = now
            for stamp in reversed(events):  # newest first; stops at the first one outside
                if stamp <= now - burst_window_seconds:
                    break
                in_window += 1
                oldest_in_window = stamp
            minute_retry = max(1, int(events[0] + 60 - now) + 1) if events else 1
            burst_retry = (max(1, int(oldest_in_window + burst_window_seconds - now) + 1)
                           if in_window else 1)
            return MeterState(
                now=now,
                day_first=self._day_first.get(vendor) if day and day[0] == day_key else None,
                month_first=(self._month_first.get(vendor)
                             if month and month[0] == month_key else None),
                daily_used=day[1] if day and day[0] == day_key else 0,
                monthly_used=month[1] if month and month[0] == month_key else 0,
                minute_used=len(events),
                burst_used=in_window,
                spend_usd=spend[1] if spend and spend[0] == month_key else 0.0,
                tokens_used=spend[2] if spend and spend[0] == month_key else 0,
                upstream_429_rate=self._rate_429(vendor, now),
                seconds_to_day_reset=_seconds_until(now, _next_day(now)),
                seconds_to_month_reset=_seconds_until(now, _next_month(now)),
                minute_retry_after=minute_retry,
                burst_retry_after=burst_retry,
            )

    def record_request(self, vendor: str) -> None:
        """Count one request that is being sent to ``vendor``."""
        with self.lock:
            now = self._clock()
            day_key, month_key = self._day_key(now), self._month_key(now)
            day = self._day.get(vendor)
            if not day or day[0] != day_key:
                self._day_first[vendor] = now
            self._day[vendor] = (day_key, (day[1] if day and day[0] == day_key else 0) + 1)
            month = self._month.get(vendor)
            if not month or month[0] != month_key:
                self._month_first[vendor] = now
            self._month[vendor] = (month_key,
                                   (month[1] if month and month[0] == month_key else 0) + 1)
            events = self._events.setdefault(vendor, deque())
            events.append(now)
            while events and events[0] <= now - 60:
                events.popleft()

    def record_cost(self, vendor: str, *, spend_usd: float = 0.0, tokens: int = 0) -> None:
        with self.lock:
            now = self._clock()
            month_key = self._month_key(now)
            prior = self._spend.get(vendor)
            base_spend, base_tokens = (prior[1], prior[2]) if prior and prior[0] == month_key \
                else (0.0, 0)
            self._spend[vendor] = (month_key, base_spend + spend_usd, base_tokens + tokens)

    def record_upstream(self, vendor: str, status_code: int) -> None:
        """Remember whether the vendor itself answered 429, for the upstream_429_rate metric."""
        with self.lock:
            now = self._clock()
            seen = self._upstream.setdefault(vendor, deque())
            seen.append((now, status_code == 429))
            while seen and seen[0][0] <= now - 300:
                seen.popleft()

    def _rate_429(self, vendor: str, now: float) -> float:
        seen = [flag for t, flag in self._upstream.get(vendor, ()) if t > now - 300]
        return 100.0 * sum(seen) / len(seen) if seen else 0.0
