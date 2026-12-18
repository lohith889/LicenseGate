"""Process-wide objects shared by the routers (stored on ``app.state.lg``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.analytics.certificates import CertificateTracker
from app.analytics.headers import HeaderMonitor
from app.compiler.schema import LicensePolicy
from app.config import Settings
from app.proxy.adapters import AdapterRegistry
from app.proxy.cache import ResponseCache
from app.proxy.meters import MeterStore
from app.security.http_client import TransportPolicy, make_client
from app.security.vault import Vault

ClientFactory = Callable[[TransportPolicy, float], httpx.AsyncClient]


def default_client_factory(policy: TransportPolicy, timeout: float) -> httpx.AsyncClient:
    return make_client(policy, timeout=timeout)


def _default_adapters() -> AdapterRegistry:
    from app.proxy.weather_adapters import register_builtin
    registry = AdapterRegistry()
    register_builtin(registry)
    return registry


@dataclass
class LGState:
    settings: Settings
    sessions: sessionmaker[Session]
    vault: Vault
    client_factory: ClientFactory = default_client_factory
    _clients: dict[TransportPolicy, httpx.AsyncClient] = field(default_factory=dict)
    # Active, human-approved policies by vendor slug (the proxy's in-memory lookup from Phase 3).
    policies: dict[str, LicensePolicy] = field(default_factory=dict)
    # "observe" (decisions are logged, not enforced) or "enforce", per active vendor policy.
    policy_modes: dict[str, str] = field(default_factory=dict)
    meters: MeterStore = field(default_factory=MeterStore)
    monitor: HeaderMonitor = field(default_factory=HeaderMonitor)
    certificates: CertificateTracker = field(default_factory=CertificateTracker)
    cache: ResponseCache = field(default_factory=ResponseCache)
    # (vendor, alert tag, UTC date) already raised, so one alert finding per day
    alerted: set[tuple[str, str, str]] = field(default_factory=set)
    # sandbox requests used per (virtual key id, UTC date); sandbox keys never touch vendor meters
    sandbox_used: dict[tuple[int, str], int] = field(default_factory=dict)
    adapters: AdapterRegistry = field(default_factory=lambda: _default_adapters())
    # Returns the LLM client for contract extraction; replaced by a double in tests.
    llm_factory: Callable[[], Any] | None = None

    def client_for(self, policy: TransportPolicy) -> httpx.AsyncClient:
        """One pooled client per distinct transport policy."""
        client = self._clients.get(policy)
        if client is None:
            client = self.client_factory(policy, self.settings.upstream_timeout_seconds)
            self._clients[policy] = client
        return client

    async def aclose(self) -> None:
        for client in self._clients.values():
            await client.aclose()
        self._clients.clear()
