"""Safe fetching of contract pages (SSRF guard, limits, HTML to text)."""

from __future__ import annotations

import pytest

from app.compiler import fetch as fetch_mod
from app.compiler.fetch import (
    FetchError,
    fetch_text,
    html_to_text,
    is_public_address,
    resolve_public,
)
from tests.doubles.vendor import EchoVendor


@pytest.mark.parametrize("ip,public", [
    ("8.8.8.8", True), ("93.184.216.34", True), ("2606:4700:4700::1111", True),
    ("127.0.0.1", False), ("10.0.0.5", False), ("172.16.9.1", False), ("192.168.1.1", False),
    ("169.254.169.254", False), ("100.64.0.1", False), ("0.0.0.0", False), ("::1", False),
    ("fe80::1", False), ("fc00::1", False), ("224.0.0.1", False), ("::ffff:127.0.0.1", False),
    ("not-an-ip", False),
])
def test_is_public_address(ip: str, public: bool) -> None:
    assert is_public_address(ip) is public


@pytest.mark.parametrize("url,code", [
    ("http://example.com/terms", "LG_FETCH_SCHEME"),
    ("ftp://example.com/terms", "LG_FETCH_SCHEME"),
    ("file:///etc/passwd", "LG_FETCH_SCHEME"),
    ("https://user:pw@example.com/", "LG_FETCH_URL"),
    ("https://localhost/x", "LG_FETCH_BLOCKED"),
    ("https://127.0.0.1/x", "LG_FETCH_BLOCKED"),
    ("https://169.254.169.254/latest/meta-data", "LG_FETCH_BLOCKED"),
    ("https://[::1]/x", "LG_FETCH_BLOCKED"),
    ("https://10.1.2.3/x", "LG_FETCH_BLOCKED"),
    ("https:///nohost", "LG_FETCH_URL"),
])
async def test_bad_urls_refused_before_any_network(url: str, code: str) -> None:
    with pytest.raises(FetchError) as err:
        await fetch_text(url)
    assert err.value.code == code


async def test_hostname_resolving_to_private_address_is_refused(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    class FakeLoop:
        async def getaddrinfo(self, host, port, type=0):  # type: ignore[no-untyped-def]
            return [(2, 1, 6, "", ("10.0.0.7", port))]

    monkeypatch.setattr(fetch_mod.asyncio, "get_running_loop", lambda: FakeLoop())
    with pytest.raises(FetchError) as err:
        await resolve_public("evil.example.com", 443)
    assert err.value.code == "LG_FETCH_BLOCKED"


async def test_mixed_public_and_private_answers_refused(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    class FakeLoop:
        async def getaddrinfo(self, host, port, type=0):  # type: ignore[no-untyped-def]
            return [(2, 1, 6, "", ("8.8.8.8", port)), (2, 1, 6, "", ("127.0.0.1", port))]

    monkeypatch.setattr(fetch_mod.asyncio, "get_running_loop", lambda: FakeLoop())
    with pytest.raises(FetchError):
        await resolve_public("rebind.example.com", 443)


async def test_fetch_returns_text_and_strips_scripts() -> None:
    page = (b"<html><head><title>x</title><script>alert(1)</script></head><body><nav>menu</nav>"
            b"<h1>Terms</h1><p>You may cache for 24 hours.</p><style>.a{}</style></body></html>")
    vendor = EchoVendor(body=page, extra_headers={"content-type": "text/html; charset=utf-8"})
    text = await fetch_text("https://docs.example.com/terms", transport=vendor.transport)
    assert "You may cache for 24 hours." in text and "Terms" in text
    assert "alert(1)" not in text and "menu" not in text and ".a{}" not in text


@pytest.mark.parametrize("ctype", ["application/pdf", "application/octet-stream", "image/png"])
async def test_unsupported_content_types(ctype: str) -> None:
    vendor = EchoVendor(body=b"%PDF", extra_headers={"content-type": ctype})
    with pytest.raises(FetchError) as err:
        await fetch_text("https://docs.example.com/x", transport=vendor.transport)
    assert err.value.code == "LG_FETCH_TYPE"


async def test_size_limit_enforced() -> None:
    vendor = EchoVendor(body=b"a" * 5000, extra_headers={"content-type": "text/plain"})
    with pytest.raises(FetchError) as err:
        await fetch_text("https://docs.example.com/x", transport=vendor.transport, max_bytes=1000)
    assert err.value.code == "LG_FETCH_TOO_LARGE"


async def test_non_200_status() -> None:
    vendor = EchoVendor(status=404, body=b"nope", extra_headers={"content-type": "text/plain"})
    with pytest.raises(FetchError) as err:
        await fetch_text("https://docs.example.com/x", transport=vendor.transport)
    assert err.value.code == "LG_FETCH_STATUS"


async def test_redirect_to_private_address_refused() -> None:
    vendor = EchoVendor(status=302, body=b"", extra_headers={"location": "https://127.0.0.1/admin"})
    with pytest.raises(FetchError) as err:
        await fetch_text("https://docs.example.com/x", transport=vendor.transport)
    assert err.value.code == "LG_FETCH_BLOCKED"


async def test_redirect_to_http_refused() -> None:
    vendor = EchoVendor(status=301, body=b"", extra_headers={"location": "http://docs.example.com/x"})
    with pytest.raises(FetchError) as err:
        await fetch_text("https://docs.example.com/x", transport=vendor.transport)
    assert err.value.code == "LG_FETCH_SCHEME"


async def test_redirect_loop_stops() -> None:
    vendor = EchoVendor(status=302, body=b"", extra_headers={"location": "https://docs.example.com/y"})
    with pytest.raises(FetchError) as err:
        await fetch_text("https://docs.example.com/x", transport=vendor.transport)
    assert err.value.code == "LG_FETCH_REDIRECTS"


def test_html_to_text_keeps_block_structure() -> None:
    out = html_to_text("<ul><li>one</li><li>two</li></ul><p>three &amp; four</p>")
    assert out.splitlines() == ["one", "two", "three & four"]


def test_decode_body_charsets() -> None:
    from app.compiler.fetch import decode_body
    assert decode_body("you’ve".encode(), "text/html; charset=utf-8") == "you’ve"
    assert decode_body("you’ve".encode("cp1252"), "text/html") == "you’ve"  # utf-8 fails, cp1252
    assert decode_body(b'<meta charset="iso-8859-1">caf\xe9', "text/html").endswith("café")
    assert "\ufffd" not in decode_body(b"plain ascii", "text/plain; charset=bogus")
