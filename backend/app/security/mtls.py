"""Client-certificate identity for services calling the proxy (mTLS).

The listener (``scripts/run_gate.py --client-ca``) verifies client certificates against the local
CA during the TLS handshake. A certificate that does not chain to the CA, or is expired, aborts
the handshake, so any certificate seen here is already verified. uvicorn does not hand the peer
certificate to the application, so this protocol records it per connection, keyed by the peer
address, and the proxy route looks it up. The certificate's common name is the service name and
must equal the service on the virtual key.
"""

from __future__ import annotations

import asyncio
from typing import Any

from cryptography import x509
from cryptography.x509.oid import NameOID
from fastapi import Request
from uvicorn.protocols.http.h11_impl import H11Protocol

from app.errors import LGError

PEERS: dict[tuple[str, int], bytes] = {}


class MTLSProtocol(H11Protocol):
    def connection_made(self, transport: asyncio.Transport) -> None:  # type: ignore[override]
        super().connection_made(transport)
        peer = transport.get_extra_info("peername")
        tls = transport.get_extra_info("ssl_object")
        der = tls.getpeercert(binary_form=True) if tls is not None else None
        self._peer_key: tuple[str, int] | None = (peer[0], peer[1]) if peer and der else None
        if self._peer_key and der:
            PEERS[self._peer_key] = der

    def connection_lost(self, exc: Exception | None) -> None:
        if getattr(self, "_peer_key", None):
            PEERS.pop(self._peer_key, None)  # type: ignore[arg-type]
        super().connection_lost(exc)


def service_from_der(der: bytes) -> str | None:
    cert = x509.load_der_x509_certificate(der)
    names = cert.subject.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(names[0].value) if names else None


def require_service_identity(request: Request, service: str) -> None:
    """Raise unless the caller presented a verified certificate naming ``service``."""
    client: Any = request.scope.get("client")
    der = PEERS.get((client[0], client[1])) if client else None
    if der is None:
        raise LGError(401, "LG_MTLS_REQUIRED", "a client certificate is required")
    if service_from_der(der) != service:
        raise LGError(403, "LG_MTLS_IDENTITY_MISMATCH",
                      "the client certificate does not belong to this key's service")
