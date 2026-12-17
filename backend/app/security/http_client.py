"""The single factory for outbound HTTP clients.

Every vendor call must use a client from :func:`make_client`. Certificate and hostname
verification are always on, the minimum TLS version comes from policy, and an optional
SHA-256 pin of the vendor's leaf certificate is checked during the TLS handshake, before any
request byte (and therefore any vendor key) is written to the connection.
"""

from __future__ import annotations

import hashlib
import ssl
import typing
from dataclasses import dataclass

import httpcore
import httpx

_TLS_VERSIONS = {"1.2": ssl.TLSVersion.TLSv1_2, "1.3": ssl.TLSVersion.TLSv1_3}


class PinMismatchError(Exception):
    """The vendor's certificate did not match any configured pin."""


@dataclass(frozen=True)
class TransportPolicy:
    min_tls: str = "1.2"
    pin_sha256: tuple[str, ...] = ()  # lowercase hex SHA-256 of the leaf certificate (DER)
    ca_bundle: str | None = None  # extra CA file for private vendors; public CAs still apply


def build_ssl_context(policy: TransportPolicy) -> ssl.SSLContext:
    if policy.min_tls not in _TLS_VERSIONS:
        raise ValueError(f"min_tls must be one of {sorted(_TLS_VERSIONS)}")
    ctx = ssl.create_default_context(cafile=policy.ca_bundle)
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.minimum_version = _TLS_VERSIONS[policy.min_tls]
    return ctx


def leaf_sha256(ssl_object: ssl.SSLObject | ssl.SSLSocket) -> str:
    der = ssl_object.getpeercert(binary_form=True)
    if not der:
        raise PinMismatchError("vendor presented no certificate")
    return hashlib.sha256(der).hexdigest()


class _PinningStream(httpcore.AsyncNetworkStream):
    def __init__(self, inner: httpcore.AsyncNetworkStream, pins: frozenset[str]) -> None:
        self._inner = inner
        self._pins = pins

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:
        return await self._inner.read(max_bytes, timeout)

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:
        await self._inner.write(buffer, timeout)

    async def aclose(self) -> None:
        await self._inner.aclose()

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,
    ) -> httpcore.AsyncNetworkStream:
        tls = await self._inner.start_tls(ssl_context, server_hostname, timeout)
        fingerprint = leaf_sha256(tls.get_extra_info("ssl_object"))
        if fingerprint not in self._pins:
            await tls.aclose()
            raise PinMismatchError(f"leaf certificate sha256 {fingerprint} is not pinned")
        return tls

    def get_extra_info(self, info: str) -> typing.Any:
        return self._inner.get_extra_info(info)


class _PinningBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, pins: frozenset[str]) -> None:
        self._inner = httpcore.AnyIOBackend()
        self._pins = pins

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        stream = await self._inner.connect_tcp(
            host, port, timeout=timeout, local_address=local_address, socket_options=socket_options
        )
        return _PinningStream(stream, self._pins)

    async def connect_unix_socket(
        self,
        path: str,
        timeout: float | None = None,
        socket_options: typing.Iterable[typing.Any] | None = None,
    ) -> httpcore.AsyncNetworkStream:
        raise PinMismatchError("unix sockets are not used for vendor calls")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def make_client(
    policy: TransportPolicy,
    *,
    timeout: float = 15.0,
    test_transport: httpx.MockTransport | None = None,
) -> httpx.AsyncClient:
    """Build an outbound client. ``test_transport`` exists for automated tests only.

    Only ``httpx.MockTransport`` is accepted there, so no caller can slip in a transport that
    skips verification.
    """
    common: dict[str, typing.Any] = {
        "timeout": timeout,
        "follow_redirects": False,  # a redirect could carry the vendor key to another host
        "trust_env": False,  # ignore ambient proxy and CA environment variables
        "headers": {"user-agent": "LicenseGate/0.1"},
    }
    if test_transport is not None:
        if not isinstance(test_transport, httpx.MockTransport):
            raise TypeError("test_transport must be an httpx.MockTransport")
        return httpx.AsyncClient(transport=test_transport, **common)

    ctx = build_ssl_context(policy)
    transport = httpx.AsyncHTTPTransport(verify=ctx, trust_env=False)
    if policy.pin_sha256:
        # httpx does not expose the network backend, so the pool is rebuilt with one that checks
        # the pin inside the handshake. Tested in tests/integration/test_vendor_tls.py.
        transport._pool = httpcore.AsyncConnectionPool(
            ssl_context=ctx,
            network_backend=_PinningBackend(frozenset(p.lower() for p in policy.pin_sha256)),
        )
    return httpx.AsyncClient(transport=transport, **common)


def is_tls_failure(exc: BaseException) -> bool:
    """True when an exception chain contains a certificate or TLS handshake failure."""
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, (ssl.SSLError, ssl.CertificateError)):
            return True
        text = str(current).lower()
        if "certificate verify failed" in text or "ssl" in text and "handshake" in text:
            return True
        current = current.__cause__ or current.__context__
    return False
