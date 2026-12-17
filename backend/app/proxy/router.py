"""``ANY /proxy/{vendor}/{path}``: authenticate the virtual key, inject the vendor key, forward.

Phase 1 forwards without policy enforcement; the policy engine plugs in at Phase 3, between key
resolution and forwarding. The request path never calls an LLM.
"""

from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app.audit.chain import append_usage
from app.db.models import ComplianceFinding, Vendor, VirtualKey
from app.db.session import utcnow_iso
from app.errors import LGError
from app.security.http_client import PinMismatchError, TransportPolicy, is_tls_failure
from app.security.redaction import REDACTOR
from app.security.vault import hmac_hash
from app.state import LGState

log = logging.getLogger("licensegate.proxy")
router = APIRouter()

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]
REQUEST_HEADER_ALLOW = {
    "accept", "accept-language", "content-type", "if-none-match", "if-modified-since",
}
RESPONSE_HEADER_ALLOW = {
    "content-type", "content-language", "cache-control", "etag", "last-modified",
    "retry-after", "deprecation", "sunset", "link",
}
RESPONSE_HEADER_PREFIXES = ("x-ratelimit", "ratelimit", "rate-limit", "x-rate-limit")


@dataclass
class KeyIdentity:
    id: int
    team: str
    service: str
    env: str
    priority: str


@dataclass
class VendorRecord:
    id: int
    slug: str
    base_url: str
    auth_style: str
    auth_name: str | None
    api_key: str | None
    policy: TransportPolicy


def _resolve_key(st: LGState, raw_key: str | None) -> KeyIdentity:
    if not raw_key:
        raise LGError(401, "LG_KEY_MISSING", "X-LG-Key header is required")
    digest = hmac_hash(st.settings.key_hmac_secret.get_secret_value(), raw_key)
    with st.sessions() as s:
        vk = s.scalars(select(VirtualKey).where(VirtualKey.key_hash == digest)).first()
    if vk is None:
        raise LGError(401, "LG_KEY_INVALID", "virtual key is not recognized")
    if not vk.is_active:
        raise LGError(401, "LG_KEY_REVOKED", "virtual key has been revoked")
    if vk.expires_at and datetime.fromisoformat(vk.expires_at) <= datetime.now(UTC):
        raise LGError(401, "LG_KEY_EXPIRED", "virtual key has expired")
    return KeyIdentity(vk.id, vk.team, vk.service, vk.env, vk.priority)


def _load_vendor(st: LGState, slug: str) -> VendorRecord:
    with st.sessions() as s:
        v = s.scalars(select(Vendor).where(Vendor.slug == slug, Vendor.is_active)).first()
    if v is None:
        raise LGError(404, "LG_VENDOR_UNKNOWN", f"vendor '{slug}' is not registered")
    api_key = st.vault.decrypt(v.encrypted_api_key) if v.encrypted_api_key else None
    policy = TransportPolicy(min_tls=v.min_tls, pin_sha256=tuple(v.pin_sha256 or ()),
                             ca_bundle=v.ca_bundle)
    return VendorRecord(v.id, v.slug, v.base_url, v.auth_style, v.auth_name, api_key, policy)


def build_upstream_url(base_url: str, path: str) -> httpx.URL:
    decoded = unquote(path)
    segments = decoded.split("/")
    if any(seg in ("..", ".") for seg in segments) or "\\" in decoded or "://" in decoded:
        raise LGError(400, "LG_PATH_REJECTED", "path contains disallowed segments")
    base = httpx.URL(base_url.rstrip("/"))
    url = httpx.URL(str(base) + "/" + path.lstrip("/"))
    if url.scheme != "https" or url.host != base.host or url.port != base.port:
        raise LGError(400, "LG_PATH_REJECTED", "path would leave the vendor's host")
    return url


async def _read_body(request: Request, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise LGError(413, "LG_BODY_TOO_LARGE", f"request body exceeds {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _outbound(request: Request, vendor: VendorRecord, url: httpx.URL
              ) -> tuple[httpx.URL, dict[str, str]]:
    headers = {k: v for k, v in request.headers.items() if k.lower() in REQUEST_HEADER_ALLOW}
    params = [(k, v) for k, v in request.query_params.multi_items()]
    if vendor.auth_style == "query" and vendor.auth_name:
        params = [(k, v) for k, v in params if k != vendor.auth_name]
        params.append((vendor.auth_name, vendor.api_key or ""))
    elif vendor.auth_style == "header" and vendor.auth_name:
        headers[vendor.auth_name] = vendor.api_key or ""
    elif vendor.auth_style == "bearer":
        headers["authorization"] = f"Bearer {vendor.api_key}"
    return url.copy_with(params=params), headers


def _response_headers(upstream: httpx.Response, request_id: str) -> dict[str, str]:
    out = {"x-lg-request-id": request_id}
    for k, v in upstream.headers.items():
        lk = k.lower()
        if lk in RESPONSE_HEADER_ALLOW or lk.startswith(RESPONSE_HEADER_PREFIXES):
            out[lk] = REDACTOR.redact(v)
    return out


def _error(status: int, code: str, message: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": REDACTOR.redact(message),
                           "request_id": request_id}},
        headers={"x-lg-request-id": request_id},
    )


def _record(st: LGState, values: dict[str, Any], finding: dict[str, Any] | None) -> None:
    with st.sessions() as s:
        append_usage(s, values)
        if finding is not None:
            exists = s.scalars(select(ComplianceFinding).where(
                ComplianceFinding.vendor_id == finding["vendor_id"],
                ComplianceFinding.rule_id == finding["rule_id"],
                ComplianceFinding.status == "open",
            )).first()
            if exists is None:
                s.add(ComplianceFinding(first_seen=utcnow_iso(), source="runtime",
                                        status="open", **finding))
                s.commit()


@router.api_route("/proxy/{vendor}/{path:path}", methods=METHODS)
async def proxy(vendor: str, path: str, request: Request) -> Response:
    st: LGState = request.app.state.lg
    started = time.perf_counter()
    request_id = uuid.uuid4().hex
    ident: KeyIdentity | None = None
    rec: VendorRecord | None = None
    finding: dict[str, Any] | None = None
    response: Response

    try:
        ident = await run_in_threadpool(_resolve_key, st, request.headers.get("x-lg-key"))
        rec = await run_in_threadpool(_load_vendor, st, vendor)
        url = build_upstream_url(rec.base_url, path)
        body = await _read_body(request, st.settings.max_request_body_bytes)
        url, headers = _outbound(request, rec, url)
        client = st.client_for(rec.policy)
        upstream = await client.send(
            client.build_request(request.method, url, headers=headers, content=body or None),
            stream=True,
        )
        try:
            content = bytearray()
            async for chunk in upstream.aiter_bytes():  # decoded; content-encoding is not forwarded
                content.extend(chunk)
                if len(content) > st.settings.max_response_body_bytes:
                    raise LGError(502, "LG_UPSTREAM_TOO_LARGE", "vendor response exceeds limit")
        finally:
            await upstream.aclose()
        response = Response(content=bytes(content), status_code=upstream.status_code,
                            headers=_response_headers(upstream, request_id))
        outcome = "forwarded"
    except LGError as exc:
        outcome = exc.code
        detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
        response = _error(exc.status_code, exc.code, str(detail.get("message", "")), request_id)
    except PinMismatchError as exc:
        outcome = "LG_UPSTREAM_PIN_MISMATCH"
        response = _error(502, outcome, "vendor certificate did not match the pinned value",
                          request_id)
        finding = {"vendor_id": rec.id if rec else None, "severity": "high",
                   "rule_id": "TLS_PIN_MISMATCH", "evidence_redacted": REDACTOR.redact(str(exc))}
    except httpx.TimeoutException:
        outcome = "LG_UPSTREAM_TIMEOUT"
        response = _error(504, outcome, "vendor did not respond in time", request_id)
    except httpx.HTTPError as exc:
        if is_tls_failure(exc):
            outcome = "LG_UPSTREAM_TLS_ERROR"
            response = _error(502, outcome, "vendor TLS verification failed; request not sent",
                              request_id)
            evidence = f"{type(exc).__name__}: {exc}"
            finding = {"vendor_id": rec.id if rec else None, "severity": "high",
                       "rule_id": "TLS_VERIFICATION_FAILED",
                       "evidence_redacted": REDACTOR.redact(evidence)[:2000]}
        else:
            outcome = "LG_UPSTREAM_UNREACHABLE"
            response = _error(502, outcome, "vendor could not be reached", request_id)
        log.warning("upstream error vendor=%s request_id=%s: %s", vendor, request_id, exc)

    values = {
        "ts": utcnow_iso(),
        "request_id": request_id,
        "vendor_id": rec.id if rec else None,
        "virtual_key_id": ident.id if ident else None,
        "team": ident.team if ident else None,
        "service": ident.service if ident else None,
        "env": ident.env if ident else None,
        "method": request.method,
        "endpoint": REDACTOR.redact("/" + path.lstrip("/"))[:512],
        "status_code": response.status_code,
        "latency_ms": int((time.perf_counter() - started) * 1000),
        "outcome": outcome,
    }
    response.background = BackgroundTask(run_in_threadpool, _record, st, values, finding)
    return response
