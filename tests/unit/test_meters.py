"""Meter counters, windows and resets, with a controllable clock."""

from __future__ import annotations

from datetime import UTC, datetime

from app.proxy.meters import MeterStore


class Clock:
    def __init__(self, iso: str = "2026-12-18T10:00:00+00:00") -> None:
        self.t = datetime.fromisoformat(iso).timestamp()

    def __call__(self) -> float:
        return self.t


def test_counts_are_per_vendor_and_only_for_recorded_requests() -> None:
    store = MeterStore(Clock())
    for _ in range(3):
        store.record_request("geo")
    store.record_request("tm")
    assert store.snapshot("geo").daily_used == 3
    assert store.snapshot("geo").monthly_used == 3
    assert store.snapshot("tm").daily_used == 1
    assert store.snapshot("nobody").daily_used == 0


def test_daily_counter_resets_at_utc_midnight_and_monthly_at_month_start() -> None:
    clock = Clock("2026-12-31T23:59:30+00:00")
    store = MeterStore(clock)
    store.record_request("geo")
    state = store.snapshot("geo")
    assert state.seconds_to_day_reset <= 31 and state.seconds_to_month_reset <= 31
    clock.t += 60  # now 2027-01-01 00:00:30
    after = store.snapshot("geo")
    assert after.daily_used == 0 and after.monthly_used == 0
    store.record_request("geo")
    assert store.snapshot("geo").daily_used == 1


def test_month_counter_survives_a_day_change_inside_the_month() -> None:
    clock = Clock("2026-12-10T12:00:00+00:00")
    store = MeterStore(clock)
    store.record_request("geo")
    clock.t += 86400
    state = store.snapshot("geo")
    assert state.daily_used == 0 and state.monthly_used == 1


def test_minute_and_burst_windows_slide() -> None:
    clock = Clock()
    store = MeterStore(clock)
    for _ in range(4):
        store.record_request("geo")
    state = store.snapshot("geo", burst_window_seconds=1)
    assert state.minute_used == 4 and state.burst_used == 4
    clock.t += 2
    state = store.snapshot("geo", burst_window_seconds=1)
    assert state.burst_used == 0 and state.minute_used == 4
    clock.t += 59
    assert store.snapshot("geo").minute_used == 0


def test_retry_after_points_to_when_the_window_frees_up() -> None:
    clock = Clock()
    store = MeterStore(clock)
    store.record_request("geo")
    clock.t += 20
    state = store.snapshot("geo")
    assert 39 <= state.minute_retry_after <= 41
    assert state.burst_retry_after >= 1


def test_spend_and_tokens_accumulate_per_month() -> None:
    clock = Clock("2026-12-18T10:00:00+00:00")
    store = MeterStore(clock)
    store.record_cost("groq", spend_usd=0.25, tokens=1000)
    store.record_cost("groq", spend_usd=0.75, tokens=500)
    state = store.snapshot("groq")
    assert state.spend_usd == 1.0 and state.tokens_used == 1500
    clock.t = datetime(2027, 1, 2, tzinfo=UTC).timestamp()
    assert store.snapshot("groq").spend_usd == 0.0


def test_upstream_429_rate_uses_recent_responses_only() -> None:
    clock = Clock()
    store = MeterStore(clock)
    for code in (200, 200, 429, 200):
        store.record_upstream("tm", code)
    assert store.snapshot("tm").upstream_429_rate == 25.0
    clock.t += 301
    assert store.snapshot("tm").upstream_429_rate == 0.0
