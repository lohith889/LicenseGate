"""Request handling without a web framework: decide, then serve from cache, defer, or forward.

``execute`` is used by the proxy route and by the deferred-queue drain, so a replayed request goes
through the same decision, metering and forwarding as a live one. The decision itself is the pure
``decide`` in ``policy_engine``; nothing here calls a model.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import unquote

import httpx
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from app.compiler.schema import LicensePolicy
from app.db.models import DeferredRequest, Vendor, VirtualKey
from app.db.session import utcnow_iso
from app.errors import LGError
from app.proxy.cache import cache_key, is_storable
from app.proxy.pii import find_pii
from app.proxy.policy_engine import Decision, RequestCtx, decide
from app.security.honeytokens import detect
from app.security.http_client import TransportPolicy
from app.security.redaction import REDACTOR
from app.security.vault import hmac_hash
from app.state import LGState

log = logging.getLogger("licensegate.proxy")

REQUEST_HEADER_ALLOW = {
    "accept", "accept-language", "content-type", "if-none-match", "if-modified-since",
}
RESPONSE_HEADER_ALLOW = {
    "content-type", "content-language", "cache-control", "etag", "last-modified",
    "retry-after", "deprecation", "sunset", "link", "tickets-sandbox",
}
RESPONSE_HEADER_PREFIXES = ("x-ratelimit", "ratelimit", "rate-limit", "x-rate-limit")
MAX_DEFER_ATTEMPTS = 5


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


@dataclass
class Inbound:
    """The part of a request the proxy forwards: allow-listed headers only."""

    method: str
    path: str
    query: list[tuple[str, str]]
    headers: dict[str, str]
    body: bytes


@dataclass
class Outcome:
    status: int
    content: bytes
    headers: dict[str, str]
    label: str  # stored in usage_events.outcome (48 characters)
    findings: list[dict[str, Any]] = field(default_factory=list)


def identify(st: LGState, raw_key: str | None, slug: str
             ) -> tuple[KeyIdentity, VendorRecord, dict[str, Vendor], LicensePolicy | None]:
    if not raw_key:
        raise LGError(401, "LG_KEY_MISSING", "X-LG-Key header is required")
    if raw_key.startswith("lg_decoy_"):
        detect(st, raw_key)
        raise LGError(401, "LG_KEY_INVALID", "virtual key is not recognized")
    digest = hmac_hash(st.settings.key_hmac_secret.get_secret_value(), raw_key)
    policy = st.policies.get(slug)
    targets = _eligible_targets(st, policy, slug) if policy else set()
    with st.sessions() as s:
        # Preserve authentication errors even when the vendor is absent or disabled.
        rows = s.execute(
            select(VirtualKey, Vendor).select_from(VirtualKey)
            .outerjoin(Vendor, Vendor.slug.in_({slug, *targets}) & Vendor.is_active)
            .where(VirtualKey.key_hash == digest)
        ).all()
    if not rows:
        raise LGError(401, "LG_KEY_INVALID", "virtual key is not recognized")
    vk = rows[0][0]
    if not vk.is_active:
        raise LGError(401, "LG_KEY_REVOKED", "virtual key has been revoked")
    if vk.expires_at and datetime.fromisoformat(vk.expires_at) <= datetime.now(UTC):
        raise LGError(401, "LG_KEY_EXPIRED", "virtual key has expired")
    ident = KeyIdentity(vk.id, vk.team, vk.service, vk.env, vk.priority)
    vendors = {v.slug: v for _, v in rows if v is not None}
    primary = _vendor_record(st, slug, vendors.get(slug))
    return ident, primary, {t: vendors[t] for t in targets if t in vendors}, policy


def load_vendor(st: LGState, slug: str) -> VendorRecord:
    with st.sessions() as s:
        v = s.scalars(select(Vendor).where(Vendor.slug == slug, Vendor.is_active)).first()
    return _vendor_record(st, slug, v)


def _vendor_record(st: LGState, slug: str, v: Vendor | None) -> VendorRecord:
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


def _outbound(inb: Inbound, vendor: VendorRecord, url: httpx.URL
              ) -> tuple[httpx.URL, dict[str, str]]:
    headers = dict(inb.headers)
    params = list(inb.query)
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


async def _send(st: LGState, vendor: VendorRecord, inb: Inbound, request_id: str
                ) -> tuple[int, bytes, dict[str, str]]:
    url, headers = _outbound(inb, vendor, build_upstream_url(vendor.base_url, inb.path))
    client = st.client_for(vendor.policy)
    upstream = await client.send(
        client.build_request(inb.method, url, headers=headers, content=inb.body or None),
        stream=True,
    )
    try:
        st.certificates.observe(vendor.id, upstream)
        content = bytearray()
        async for chunk in upstream.aiter_bytes():  # decoded; content-encoding is not forwarded
            content.extend(chunk)
            if len(content) > st.settings.max_response_body_bytes:
                raise LGError(502, "LG_UPSTREAM_TOO_LARGE", "vendor response exceeds limit")
    finally:
        await upstream.aclose()
    return upstream.status_code, bytes(content), _response_headers(upstream, request_id)


def refusal(decision: Decision, request_id: str) -> Outcome:
    body = {"error": {"code": decision.code or "LG_REFUSED",
                      "message": f"request refused by policy ({decision.reason})",
                      "request_id": request_id}}
    headers = {"content-type": "application/json", "x-lg-request-id": request_id}
    if decision.rule:
        headers["x-lg-rule"] = decision.rule
    if decision.retry_after:
        headers["retry-after"] = str(decision.retry_after)
    return Outcome(decision.status, json.dumps(body).encode(), headers,
                   f"enforced:{decision.label}"[:48])


def _without_failover(policy: LicensePolicy) -> LicensePolicy:
    rules = [r for r in policy.enforcement_rules if r.action != "failover"]
    return policy.model_copy(update={"enforcement_rules": rules})


def _active_targets(st: LGState, targets: set[str]) -> dict[str, Vendor]:
    # Keep encrypted records local to this request. Only decrypt the selected target.
    with st.sessions() as s:
        rows = s.scalars(select(Vendor).where(Vendor.slug.in_(targets), Vendor.is_active))
        return {v.slug: v for v in rows}


def _eligible_targets(st: LGState, policy: LicensePolicy, source: str) -> set[str]:
    """Targets a failover rule may use: an adapter is registered and the vendor is active."""
    targets = {str(r.params["target_vendor"]) for r in policy.enforcement_rules
               if r.action == "failover" and r.params.get("target_vendor")}
    return {t for t in targets if st.adapters.lookup(source, t) is not None}


def _rewrite_model(body: bytes, source: str | None, target: str) -> bytes:
    try:
        doc = json.loads(body)
    except ValueError:
        return body
    if isinstance(doc, dict) and "model" in doc and (source is None or doc["model"] == source):
        doc["model"] = target
        return json.dumps(doc).encode()
    return body


def _record_cost(st: LGState, slug: str, policy: LicensePolicy, content: bytes) -> None:
    """Token and spend meters: read the vendor's usage block and price it from the policy."""
    if policy.billing.meter not in ("tokens", "spend_usd"):
        return
    try:
        doc = json.loads(content)
    except ValueError:
        return
    if not isinstance(doc, dict) or not isinstance(doc.get("usage"), dict):
        return
    tokens = int(doc["usage"].get("total_tokens") or 0)
    price = policy.billing.price_per_1k_tokens.get(str(doc.get("model")), 0.0)
    st.meters.record_cost(slug, spend_usd=tokens / 1000 * price, tokens=tokens)


def enqueue_deferred(st: LGState, ident: KeyIdentity, vendor: str, inb: Inbound,
                     retry_after: int) -> int:
    due = (datetime.now(UTC) + timedelta(seconds=retry_after)).isoformat(timespec="microseconds")
    with st.sessions() as s:
        row = DeferredRequest(
            created_at=utcnow_iso(), due_at=due, vendor_slug=vendor, virtual_key_id=ident.id,
            team=ident.team, service=ident.service, env=ident.env, priority=ident.priority,
            method=inb.method, path=inb.path, query=[list(q) for q in inb.query],
            headers=inb.headers, body_enc=st.vault.seal(inb.body))
        s.add(row)
        s.commit()
        return row.id


async def execute(st: LGState, ident: KeyIdentity, rec: VendorRecord, inb: Inbound,
                  request_id: str, *, replay: bool = False,
                  vendors: dict[str, Vendor] | None = None,
                  lookup_policy: LicensePolicy | None = None) -> Outcome:
    sandbox = ident.env == "dev"
    if sandbox and not replay:
        used_key = (ident.id, utcnow_iso()[:10])
        used = st.sandbox_used.get(used_key, 0)
        if used >= st.settings.sandbox_daily_requests:
            raise LGError(429, "LG_SANDBOX_CAP",
                          "sandbox key reached its daily cap of "
                          f"{st.settings.sandbox_daily_requests} requests")
        st.sandbox_used[used_key] = used + 1
    policy = st.policies.get(rec.slug)
    if policy is None:
        if st.settings.require_policy:
            raise LGError(403, "LG_NO_POLICY",
                          f"vendor '{rec.slug}' has no active approved policy")
        status, content, headers = await _send(st, rec, inb, request_id)
        notices = st.monitor.inspect(rec.slug, rec.id, headers, None, st.meters,
                                     st.settings.reconciliation_tolerance_pct)
        return Outcome(status, content, headers, "forwarded", notices)

    enforce = st.policy_modes.get(rec.slug, "observe") == "enforce"
    ctx = RequestCtx(rec.slug, ident.env, ident.priority, ident.team, ident.service,
                     inb.method, inb.path)
    findings: list[dict[str, Any]] = []
    if not policy.legal_invariants.pii_allowed:
        pii_types = find_pii([inb.body, *(f"{k}={v}" for k, v in inb.query)])
        if pii_types:
            if enforce:
                raise LGError(403, "LG_PII_BLOCKED",
                              f"vendor '{rec.slug}' does not allow personal data "
                              f"({', '.join(pii_types)}); request not sent")
            findings.append({"vendor_id": rec.id, "severity": "high", "rule_id": "PII_TO_VENDOR",
                             "evidence_redacted": f"policy pii_allowed=false; request contains "
                                                  f"{', '.join(pii_types)} (observe mode, sent)"})
    # Deferred replay and a policy change during body intake need a fresh lookup.
    if vendors is None or lookup_policy is not policy:
        eligible = _eligible_targets(st, policy, rec.slug)
        vendors = await run_in_threadpool(_active_targets, st, eligible) if eligible else {}
    usable_targets = vendors
    key: str | None = None

    with st.meters.lock:
        state = st.meters.snapshot(rec.slug, policy.billing.burst_window_seconds or 1)
        decision = decide(ctx, state, policy)
        if decision.action == "failover" and decision.params["to"] not in usable_targets:
            findings.append({"vendor_id": rec.id, "severity": "medium",
                             "rule_id": "FAILOVER_UNAVAILABLE",
                             "evidence_redacted": f"no adapter or active vendor for "
                                                  f"{rec.slug} -> {decision.params['to']}"})
            decision = decide(ctx, state, _without_failover(policy))
        shadow = decision
        if not enforce:
            decision = Decision("allow", "observed", metrics=decision.metrics)
        hit = None
        if decision.action == "allow" and decision.cache_ttl:
            key = cache_key(ident.team, rec.slug, inb.method, inb.path, inb.query, inb.body)
            hit = st.cache.get(key)
        # a sandbox (dev) key never uses the vendor meter
        if not decision.refuses and hit is None and not sandbox:
            counted = str(decision.params["to"]) if decision.action == "failover" else rec.slug
            st.meters.record_request(counted)

    today = utcnow_iso()[:10]
    for tag in shadow.alerts:
        marker = (rec.slug, tag, today)
        if marker not in st.alerted:
            st.alerted.add(marker)
            pct = shadow.metrics.get("quota_pct")
            findings.append({"vendor_id": rec.id, "severity": "medium", "rule_id": "POLICY_ALERT",
                             "evidence_redacted": f"{rec.slug}: {tag} fired"
                                                  + (f" at {pct:.0f}% of quota" if pct else "")})

    suffix = f"observed:{shadow.label}" if not enforce and shadow.action != "allow" else None

    if decision.refuses:
        if decision.action == "defer":
            if replay:
                return Outcome(202, b"", {"retry-after": str(decision.retry_after or 60)},
                               "still_deferred", findings)
            queue_id = await run_in_threadpool(enqueue_deferred, st, ident, rec.slug, inb,
                                               decision.retry_after or 60)
            body = {"deferred": True, "queue_id": queue_id, "request_id": request_id,
                    "retry_after": decision.retry_after}
            headers = {"content-type": "application/json", "x-lg-request-id": request_id,
                       "x-lg-deferred": str(queue_id)}
            return Outcome(202, json.dumps(body).encode(), headers,
                           f"enforced:{decision.label}"[:48], findings)
        out = refusal(decision, request_id)
        out.findings = findings
        return out

    if hit is not None:
        cached, remaining = hit
        headers = {**cached.headers, "x-lg-request-id": request_id,
                   "x-lg-cache": f"HIT; ttl={remaining}"}
        return Outcome(cached.status, cached.content, headers, "cache_hit", findings)

    label = "forwarded"
    target = rec
    if decision.action == "failover":
        target_slug = str(decision.params["to"])
        adapter = st.adapters.lookup(rec.slug, target_slug)
        assert adapter is not None  # usable_targets only holds vendors with an adapter
        try:
            path, query = adapter.request(inb.path, list(inb.query))
        except (ValueError, KeyError):
            # This request has no equivalent at the backup: the primary serves it.
            findings.append({"vendor_id": rec.id, "severity": "low",
                             "rule_id": "FAILOVER_UNSUPPORTED_REQUEST",
                             "evidence_redacted": f"{rec.slug} request has no equivalent at "
                                                  f"{target_slug}"})
        else:
            target = _vendor_record(st, target_slug, usable_targets[target_slug])
            inb = replace(inb, path=path, query=query)
            label = f"failover:{target_slug}"[:48]
    elif decision.action == "downgrade_model":
        inb = replace(inb, body=_rewrite_model(inb.body, decision.params.get("from"),
                                               str(decision.params["to"])))
        label = "downgrade_model"

    status, content, headers = await _send(st, target, inb, request_id)
    st.meters.record_upstream(target.slug, status)
    findings.extend(st.monitor.inspect(target.slug, target.id, headers,
                                       st.policies.get(target.slug), st.meters,
                                       st.settings.reconciliation_tolerance_pct))
    if decision.action == "failover" and target is not rec:
        adapter = st.adapters.lookup(rec.slug, target.slug)
        assert adapter is not None
        if status < 400:
            try:
                content = adapter.response(content)
            except ValueError:  # includes pydantic.ValidationError
                findings.append({"vendor_id": target.id, "severity": "medium",
                                 "rule_id": "FAILOVER_RESPONSE_UNMAPPED",
                                 "evidence_redacted": f"{target.slug} answer did not match the "
                                                      f"expected shape"})
                status, content = 502, b'{"error":{"code":"LG_FAILOVER_RESPONSE",' \
                    b'"message":"the backup vendor answer could not be mapped"}}'
                headers = {"content-type": "application/json"}
        headers["x-lg-failover"] = target.slug
    else:
        _record_cost(st, rec.slug, policy, content)
        if key is not None and decision.cache_ttl:
            headers["x-lg-cache"] = "MISS"
            if is_storable(inb.method, status, headers):
                st.cache.put(key, status, content, headers, decision.cache_ttl)
    if suffix:
        label = suffix[:48]
    return Outcome(status, content, headers, label, findings)
