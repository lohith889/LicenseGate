"""An in-memory vendor that records what the proxy sent and echoes it back."""

from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx


@dataclass
class EchoVendor:
    status: int = 200
    extra_headers: dict[str, str] = field(default_factory=dict)
    body: bytes | None = None
    requests: list[httpx.Request] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.body is not None:
            return httpx.Response(self.status, content=self.body, headers=self.extra_headers)
        payload = {"method": request.method, "url": str(request.url),
                   "headers": dict(request.headers), "body": request.content.decode()}
        headers = {"content-type": "application/json", **self.extra_headers}
        return httpx.Response(self.status, content=json.dumps(payload).encode(), headers=headers)

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)
