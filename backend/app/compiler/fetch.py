"""Fetch a contract or terms page safely (PLAN.md 3.7, rule 2) and turn it into plain text.

Defenses: HTTPS only, no credentials in the URL, every resolved address must be public (checked
again at connect time, so DNS rebinding cannot swap in a private address), size and time limits,
and redirects are followed only a few times with the same checks on each hop.
"""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import typing
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from app.compiler.pdf import MAX_PDF_BYTES, PdfError, pdf_to_text
from app.security.http_client import TransportPolicy, build_ssl_context

MAX_BYTES = 3_000_000
MAX_REDIRECTS = 3
TEXT_TYPES = ("text/html", "text/plain", "text/markdown", "application/xhtml+xml",
              "application/pdf")


class FetchError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def is_public_address(ip: str) -> bool:
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        addr = addr.ipv4_mapped
    return not (addr.is_private or addr.is_loopback or addr.is_link_local or addr.is_multicast
                or addr.is_reserved or addr.is_unspecified or addr.is_global is False)


async def resolve_public(host: str, port: int) -> list[str]:
    """Resolve ``host`` and return its addresses, or raise if any is not public."""
    loop = asyncio.get_running_loop()
    try:
        infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as exc:
        raise FetchError("LG_FETCH_DNS", f"cannot resolve {host}") from exc
    addrs = sorted({str(info[4][0]) for info in infos})
    if not addrs:
        raise FetchError("LG_FETCH_DNS", f"no addresses for {host}")
    for a in addrs:
        if not is_public_address(a):
            raise FetchError("LG_FETCH_BLOCKED", f"{host} resolves to a non-public address")
    return addrs


class _PublicOnlyBackend(httpcore.AsyncNetworkBackend):
    """Resolves the host itself, refuses non-public addresses, then connects to the checked IP."""

    def __init__(self) -> None:
        self._inner = httpcore.AnyIOBackend()

    async def connect_tcp(self, host: str, port: int, timeout: float | None = None,
                          local_address: str | None = None,
                          socket_options: typing.Iterable[typing.Any] | None = None,
                          ) -> httpcore.AsyncNetworkStream:
        addrs = await resolve_public(host, port)
        return await self._inner.connect_tcp(addrs[0], port, timeout=timeout,
                                             local_address=local_address,
                                             socket_options=socket_options)

    async def connect_unix_socket(self, path: str, timeout: float | None = None,
                                  socket_options: typing.Iterable[typing.Any] | None = None,
                                  ) -> httpcore.AsyncNetworkStream:
        raise FetchError("LG_FETCH_BLOCKED", "unix sockets are not allowed")

    async def sleep(self, seconds: float) -> None:
        await self._inner.sleep(seconds)


def _check_url(url: str) -> httpx.URL:
    parts = urlsplit(url)
    if parts.scheme != "https":
        raise FetchError("LG_FETCH_SCHEME", "only https:// URLs can be fetched")
    if not parts.hostname:
        raise FetchError("LG_FETCH_URL", "URL has no host")
    if parts.username or parts.password:
        raise FetchError("LG_FETCH_URL", "URL must not contain credentials")
    if parts.hostname.lower() in ("localhost", "metadata.google.internal"):
        raise FetchError("LG_FETCH_BLOCKED", "host is not allowed")
    try:
        ipaddress.ip_address(parts.hostname)
    except ValueError:
        pass
    else:
        if not is_public_address(parts.hostname):
            raise FetchError("LG_FETCH_BLOCKED", "address is not public")
    return httpx.URL(url)


def _make_client(timeout: float, transport: httpx.AsyncBaseTransport | None) -> httpx.AsyncClient:
    if transport is None:
        ctx = build_ssl_context(TransportPolicy())
        pool = httpx.AsyncHTTPTransport(verify=ctx, trust_env=False)
        pool._pool = httpcore.AsyncConnectionPool(ssl_context=ctx,
                                                  network_backend=_PublicOnlyBackend())
        transport = pool
    return httpx.AsyncClient(transport=transport, timeout=timeout, follow_redirects=False,
                             trust_env=False, headers={"user-agent": "LicenseGate-Compiler/0.1"})


async def fetch_text(url: str, *, timeout: float = 20.0, max_bytes: int = MAX_BYTES,
                     transport: httpx.AsyncBaseTransport | None = None) -> str:
    """Fetch ``url`` and return readable text. ``transport`` is for automated tests only."""
    current = _check_url(url)
    async with _make_client(timeout, transport) as client:
        for _ in range(MAX_REDIRECTS + 1):
            if transport is None:
                await resolve_public(current.host, current.port or 443)  # fail fast, clear error
            try:
                resp = await client.send(client.build_request("GET", current), stream=True)
            except httpx.TimeoutException as exc:
                raise FetchError("LG_FETCH_TIMEOUT", "fetch timed out") from exc
            except httpx.HTTPError as exc:
                raise FetchError("LG_FETCH_FAILED", f"fetch failed: {type(exc).__name__}") from exc
            try:
                if resp.is_redirect:
                    location = resp.headers.get("location")
                    if not location:
                        raise FetchError("LG_FETCH_FAILED", "redirect without Location")
                    current = _check_url(urljoin(str(current), location))
                    continue
                if resp.status_code != 200:
                    raise FetchError("LG_FETCH_STATUS", f"server answered {resp.status_code}")
                ctype = resp.headers.get("content-type", "").split(";")[0].strip().lower()
                if ctype not in TEXT_TYPES:
                    raise FetchError("LG_FETCH_TYPE", f"content type '{ctype}' is not supported "
                                     "(paste the text instead)")
                limit = max(max_bytes, MAX_PDF_BYTES) if ctype == "application/pdf" else max_bytes
                declared = resp.headers.get("content-length")
                if declared and declared.isdigit() and int(declared) > limit:
                    raise FetchError("LG_FETCH_TOO_LARGE", f"document exceeds {limit} bytes")
                body = bytearray()
                async for chunk in resp.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > limit:
                        raise FetchError("LG_FETCH_TOO_LARGE", f"document exceeds {limit} bytes")
            finally:
                await resp.aclose()
            if ctype == "application/pdf":
                try:
                    return await pdf_to_text(bytes(body))
                except PdfError as exc:
                    raise FetchError(exc.code, str(exc)) from exc
            text = decode_body(bytes(body), resp.headers.get("content-type", ""))
            return html_to_text(text) if ctype != "text/plain" and ctype != "text/markdown" \
                else normalize_text(text)
    raise FetchError("LG_FETCH_REDIRECTS", "too many redirects")


_SKIP_TAGS = {"script", "style", "noscript", "svg", "head", "template", "nav", "footer"}
_BLOCK_TAGS = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "section",
               "article", "table", "ul", "ol", "pre", "blockquote", "dt", "dd"}


class _TextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _SKIP_TAGS:
            self._skip += 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in _SKIP_TAGS and self._skip:
            self._skip -= 1
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._skip:
            self.parts.append(data)


def decode_body(body: bytes, content_type: str) -> str:
    """Decode with the declared charset, else UTF-8, else Windows-1252 (never silently mangle)."""
    declared = "utf-8"
    header = re.search(r"charset=([\w-]+)", content_type, re.I)
    if header:
        declared = header.group(1)
    else:
        meta = re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.I)
        if meta:
            declared = meta.group(1).decode("ascii", errors="ignore") or "utf-8"
    for enc in (declared, "utf-8", "cp1252"):
        try:
            return body.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return body.decode("utf-8", errors="replace")


def normalize_text(text: str) -> str:
    text = re.sub(r"[ \t\r\f\v\u00a0]+", " ", text)
    text = re.sub(r" ?\n ?", "\n", text)
    return re.sub(r"\n{2,}", "\n", text).strip()


def html_to_text(html: str) -> str:
    parser = _TextExtractor()
    parser.feed(html)
    parser.close()
    return normalize_text("".join(parser.parts))
