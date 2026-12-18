"""In-memory response cache (PLAN.md 3.8 "Cache legality").

The decision engine decides *whether* a response may be cached and for how long; this module only
stores and serves. Key = team, vendor, method, path, sorted query and a hash of the body, so teams
never share entries. The key is hashed, so query strings (which can carry keys) are never stored.
"""

from __future__ import annotations

import hashlib
import threading
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class CachedResponse:
    status: int
    content: bytes
    headers: Mapping[str, str]
    stored_at: float
    ttl: int


def cache_key(team: str, vendor: str, method: str, path: str,
              query: Sequence[tuple[str, str]], body: bytes) -> str:
    material = "\n".join([team, vendor, method.upper(), path,
                          "&".join(f"{k}={v}" for k, v in sorted(query)),
                          hashlib.sha256(body).hexdigest()])
    return hashlib.sha256(material.encode()).hexdigest()


def is_storable(method: str, status: int, headers: Mapping[str, str]) -> bool:
    """Only successful GETs, and never when the vendor says not to keep the response."""
    if method.upper() != "GET" or status != 200:
        return False
    control = {part.strip().lower().split("=")[0]
               for part in headers.get("cache-control", "").split(",")}
    return not control & {"no-store", "private"}


class ResponseCache:
    def __init__(self, max_entries: int = 1000, max_bytes: int = 20_000_000,
                 clock: Callable[[], float] = time.time) -> None:
        self._max_entries, self._max_bytes, self._clock = max_entries, max_bytes, clock
        self._items: OrderedDict[str, CachedResponse] = OrderedDict()
        self._bytes = 0
        self._lock = threading.Lock()

    def get(self, key: str) -> tuple[CachedResponse, int] | None:
        """The entry and its remaining seconds, or ``None`` when absent or expired."""
        with self._lock:
            item = self._items.get(key)
            if item is None:
                return None
            remaining = int(item.stored_at + item.ttl - self._clock())
            if remaining <= 0:
                self._drop(key)
                return None
            self._items.move_to_end(key)
            return item, remaining

    def put(self, key: str, status: int, content: bytes, headers: Mapping[str, str],
            ttl: int) -> bool:
        if ttl <= 0 or len(content) > self._max_bytes // 4:
            return False
        with self._lock:
            if key in self._items:
                self._drop(key)
            self._items[key] = CachedResponse(status, content, dict(headers), self._clock(), ttl)
            self._bytes += len(content)
            while len(self._items) > self._max_entries or self._bytes > self._max_bytes:
                self._drop(next(iter(self._items)))
            return True

    def _drop(self, key: str) -> None:
        item = self._items.pop(key, None)
        if item is not None:
            self._bytes -= len(item.content)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
            self._bytes = 0
