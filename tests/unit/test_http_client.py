from __future__ import annotations

import ssl

import httpx
import pytest

from app.security.http_client import (
    TransportPolicy,
    build_ssl_context,
    is_tls_failure,
    make_client,
)


def test_context_always_verifies() -> None:
    ctx = build_ssl_context(TransportPolicy())
    assert ctx.verify_mode == ssl.CERT_REQUIRED
    assert ctx.check_hostname is True
    assert ctx.minimum_version == ssl.TLSVersion.TLSv1_2


def test_min_tls_13() -> None:
    assert build_ssl_context(TransportPolicy(min_tls="1.3")).minimum_version == \
        ssl.TLSVersion.TLSv1_3


@pytest.mark.parametrize("v", ["1.0", "1.1", "", "tls1.2"])
def test_weak_or_unknown_tls_refused(v: str) -> None:
    with pytest.raises(ValueError):
        build_ssl_context(TransportPolicy(min_tls=v))


def test_only_mock_transport_accepted_for_tests() -> None:
    with pytest.raises(TypeError):
        make_client(TransportPolicy(), test_transport=httpx.AsyncHTTPTransport(verify=False))  # type: ignore[arg-type]


def test_client_does_not_follow_redirects_or_trust_env() -> None:
    client = make_client(TransportPolicy())
    assert client.follow_redirects is False
    assert client.trust_env is False


def test_tls_failure_detection() -> None:
    inner = ssl.SSLCertVerificationError(1, "certificate verify failed: certificate has expired")
    outer = httpx.ConnectError("boom")
    outer.__cause__ = inner
    assert is_tls_failure(outer)
    assert not is_tls_failure(httpx.ConnectError("connection refused"))
