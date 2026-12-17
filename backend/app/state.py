"""Process-wide objects shared by the routers (stored on ``app.state.lg``)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.security.http_client import TransportPolicy, make_client
from app.security.vault import Vault

ClientFactory = Callable[[TransportPolicy, float], httpx.AsyncClient]


def default_client_factory(policy: TransportPolicy, timeout: float) -> httpx.AsyncClient:
    return make_client(policy, timeout=timeout)


@dataclass
class LGState:
    settings: Settings
    sessions: sessionmaker[Session]
    vault: Vault
    client_factory: ClientFactory = default_client_factory
    _clients: dict[TransportPolicy, httpx.AsyncClient] = field(default_factory=dict)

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
