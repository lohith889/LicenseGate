"""Response cache: keys, expiry, bounds, and what may be stored."""

from __future__ import annotations

from app.proxy.cache import ResponseCache, cache_key, is_storable


class Clock:
    t = 1000.0

    def __call__(self) -> float:
        return self.t


def key(team: str = "a", query: list[tuple[str, str]] | None = None, body: bytes = b"") -> str:
    return cache_key(team, "geo", "GET", "/v1/search", query or [("q", "x")], body)


def test_key_is_scoped_per_team_and_depends_on_query_and_body() -> None:
    assert key("a") != key("b")
    assert key(query=[("q", "x")]) != key(query=[("q", "y")])
    assert key(body=b"1") != key(body=b"2")
    assert key(query=[("a", "1"), ("b", "2")]) == key(query=[("b", "2"), ("a", "1")])


def test_key_never_contains_the_query_text() -> None:
    assert "secret" not in key(query=[("apikey", "secret")])


def test_entries_expire_and_report_remaining_seconds() -> None:
    clock = Clock()
    cache = ResponseCache(clock=clock)
    assert cache.put("k", 200, b"data", {"content-type": "text/plain"}, ttl=60)
    hit = cache.get("k")
    assert hit is not None and hit[0].content == b"data" and hit[1] == 60
    clock.t += 59
    assert cache.get("k") is not None
    clock.t += 2
    assert cache.get("k") is None


def test_zero_ttl_is_never_stored() -> None:
    cache = ResponseCache()
    assert not cache.put("k", 200, b"x", {}, ttl=0)
    assert cache.get("k") is None


def test_bounds_evict_the_oldest_entries() -> None:
    cache = ResponseCache(max_entries=2)
    for name in ("a", "b", "c"):
        cache.put(name, 200, b"x", {}, ttl=60)
    assert cache.get("a") is None and cache.get("c") is not None


def test_oversized_bodies_are_not_stored() -> None:
    cache = ResponseCache(max_bytes=100)
    assert not cache.put("k", 200, b"x" * 30, {}, ttl=60)


def test_only_successful_gets_without_no_store_are_storable() -> None:
    assert is_storable("GET", 200, {})
    assert not is_storable("POST", 200, {})
    assert not is_storable("GET", 429, {})
    assert not is_storable("GET", 200, {"cache-control": "no-store"})
    assert not is_storable("GET", 200, {"cache-control": "private, max-age=10"})
    assert is_storable("GET", 200, {"cache-control": "public, max-age=10"})
