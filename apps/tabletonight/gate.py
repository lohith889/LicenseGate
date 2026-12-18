"""The only way TableTonight reaches a vendor: the LicenseGate proxy, with a virtual key.

No vendor key exists in this app. The gate URL must be HTTPS and certificates are always
verified (against the local CA bundle when one is given). A service may present a client
certificate for mTLS.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import httpx


@dataclass
class GateResult:
    ok: bool
    status: int
    data: Any = None
    code: str | None = None  # LicenseGate or vendor error code when not ok
    failover: str | None = None  # vendor that actually served the call, when failed over
    cache: str | None = None


class GateClient:
    def __init__(self, base_url: str, keys: dict[str, str], *, ca_bundle: str | None = None,
                 client_cert: tuple[str, str] | None = None,
                 http_client: httpx.Client | None = None, timeout: float = 20.0) -> None:
        if http_client is None:
            if not base_url.startswith("https://"):
                raise ValueError("the gate URL must use https://")
            http_client = httpx.Client(base_url=base_url, verify=ca_bundle or True,
                                       cert=client_cert, timeout=timeout)
        self._http = http_client
        self._keys = keys

    def configured(self, role: str) -> bool:
        return bool(self._keys.get(role))

    def call(self, role: str, vendor: str, path: str, *, method: str = "GET",
             params: dict[str, Any] | None = None, json: Any = None) -> GateResult:
        key = self._keys.get(role)
        if not key:
            return GateResult(False, 503, code="NOT_CONFIGURED")
        try:
            r = self._http.request(method, f"/proxy/{vendor}/{path.lstrip('/')}", params=params,
                                   json=json, headers={"x-lg-key": key})
        except httpx.HTTPError:
            return GateResult(False, 502, code="GATE_UNREACHABLE")
        failover, cache = r.headers.get("x-lg-failover"), r.headers.get("x-lg-cache")
        try:
            body = r.json()
        except ValueError:
            body = None
        if r.status_code >= 400:
            code = body.get("error", {}).get("code") if isinstance(body, dict) and isinstance(
                body.get("error"), dict) else None
            return GateResult(False, r.status_code, code=code or f"HTTP_{r.status_code}")
        return GateResult(True, r.status_code, body, failover=failover, cache=cache)
