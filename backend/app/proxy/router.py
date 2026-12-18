"""``ANY /proxy/{vendor}/{path}``: authenticate the virtual key, then ``core.execute``.

The route parses the request and records the usage event; the decision, cache, failover, deferral
and forwarding live in ``core``. The request path never calls an LLM.
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from sqlalchemy import select
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool

from app.audit.chain import append_usage
from app.db.models import ComplianceFinding
from app.db.session import utcnow_iso
from app.errors import LGError
from app.proxy.core import (
    REQUEST_HEADER_ALLOW,
    Inbound,
    KeyIdentity,
    Outcome,
    VendorRecord,
    build_upstream_url,
    execute,
    identify,
)
from app.security.http_client import PinMismatchError, is_tls_failure
from app.security.mtls import require_service_identity
from app.security.redaction import REDACTOR
from app.state import LGState

log = logging.getLogger("licensegate.proxy")
router = APIRouter()

METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"]

__all__ = ["build_upstream_url", "router"]


async def _read_body(request: Request, limit: int) -> bytes:
    chunks: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > limit:
            raise LGError(413, "LG_BODY_TOO_LARGE", f"request body exceeds {limit} bytes")
        chunks.append(chunk)
    return b"".join(chunks)


def _error(status: int, code: str, message: str, request_id: str) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"code": code, "message": REDACTOR.redact(message),
                           "request_id": request_id}},
        headers={"x-lg-request-id": request_id},
    )


def _record(st: LGState, values: dict[str, Any], findings: list[dict[str, Any]]) -> None:
    with st.sessions() as s:
        event = append_usage(s, values)
        for finding in findings:
            source = finding.get("source", "runtime")
            if (finding["rule_id"] in {"UPSTREAM_DEPRECATION", "UPSTREAM_SUNSET"}
                    and finding["vendor_id"] == event.vendor_id):
                finding = {**finding, "evidence_redacted": (
                    f"{finding['evidence_redacted']}. Usage event #{event.id}")}
            exists = s.scalars(select(ComplianceFinding).where(
                ComplianceFinding.source == source,
                ComplianceFinding.vendor_id == finding["vendor_id"],
                ComplianceFinding.rule_id == finding["rule_id"],
                ComplianceFinding.status == "open",
            )).first()
            if exists is None:
                s.add(ComplianceFinding(first_seen=utcnow_iso(), status="open",
                                        **{"source": source, **finding}))
                s.commit()
    st.certificates.flush(st.sessions)


@router.api_route("/proxy/{vendor}/{path:path}", methods=METHODS)
async def proxy(vendor: str, path: str, request: Request) -> Response:
    st: LGState = request.app.state.lg
    started = time.perf_counter()
    request_id = uuid.uuid4().hex
    ident: KeyIdentity | None = None
    rec: VendorRecord | None = None
    findings: list[dict[str, Any]] = []
    response: Response

    try:
        ident, rec, vendors, lookup_policy = await run_in_threadpool(
            identify, st, request.headers.get("x-lg-key"), vendor)
        # Sandbox (dev) keys are for laptops without service certificates; they are capped,
        # expiring and never use vendor meters. Server TLS verification still applies.
        if st.settings.mtls_required and ident.env != "dev":
            require_service_identity(request, ident.service)
        build_upstream_url(rec.base_url, path)  # reject a bad path before reading the body
        body = await _read_body(request, st.settings.max_request_body_bytes)
        inbound = Inbound(
            method=request.method, path=path, query=list(request.query_params.multi_items()),
            headers={k: v for k, v in request.headers.items() if k.lower() in REQUEST_HEADER_ALLOW},
            body=body)
        outcome: Outcome = await execute(st, ident, rec, inbound, request_id,
                                         vendors=vendors, lookup_policy=lookup_policy)
        findings = outcome.findings
        response = Response(content=outcome.content, status_code=outcome.status,
                            headers=outcome.headers)
        label = outcome.label
    except LGError as exc:
        label = exc.code
        detail: dict[str, Any] = exc.detail if isinstance(exc.detail, dict) else {}
        response = _error(exc.status_code, exc.code, str(detail.get("message", "")), request_id)
    except PinMismatchError as exc:
        label = "LG_UPSTREAM_PIN_MISMATCH"
        response = _error(502, label, "vendor certificate did not match the pinned value",
                          request_id)
        findings = [{"vendor_id": rec.id if rec else None, "severity": "high",
                     "rule_id": "TLS_PIN_MISMATCH", "evidence_redacted": REDACTOR.redact(str(exc))}]
    except httpx.TimeoutException:
        label = "LG_UPSTREAM_TIMEOUT"
        response = _error(504, label, "vendor did not respond in time", request_id)
    except httpx.HTTPError as exc:
        if is_tls_failure(exc):
            label = "LG_UPSTREAM_TLS_ERROR"
            response = _error(502, label, "vendor TLS verification failed; request not sent",
                              request_id)
            evidence = f"{type(exc).__name__}: {exc}"
            findings = [{"vendor_id": rec.id if rec else None, "severity": "high",
                         "rule_id": "TLS_VERIFICATION_FAILED",
                         "evidence_redacted": REDACTOR.redact(evidence)[:2000]}]
        else:
            label = "LG_UPSTREAM_UNREACHABLE"
            response = _error(502, label, "vendor could not be reached", request_id)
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
        "outcome": label,
    }
    response.background = BackgroundTask(run_in_threadpool, _record, st, values, findings)
    return response
