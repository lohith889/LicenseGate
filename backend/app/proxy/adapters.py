"""Response adapters for failover (PLAN.md 3.8).

Two vendors that do the same job return different shapes. A failover from vendor A to vendor B
therefore needs an adapter that rewrites the request for B and maps B's answer to A's shape.
Without a registered adapter a failover is refused and the request is served by the primary.
Real adapters (OpenWeather and Open-Meteo) are added with the reference app in Phase 6.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

Query = list[tuple[str, str]]


@dataclass(frozen=True)
class FailoverAdapter:
    request: Callable[[str, Query], tuple[str, Query]]
    response: Callable[[bytes], bytes]


class AdapterRegistry:
    def __init__(self) -> None:
        self._items: dict[tuple[str, str], FailoverAdapter] = {}

    def register(self, source: str, target: str, adapter: FailoverAdapter) -> None:
        self._items[(source, target)] = adapter

    def lookup(self, source: str, target: str) -> FailoverAdapter | None:
        return self._items.get((source, target))
