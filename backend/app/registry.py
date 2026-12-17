"""Vendor registration rules (the Phase 1 slice of the validator in PLAN.md 4.2)."""

from __future__ import annotations

import re
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, SecretStr, field_validator

from app.errors import LGError

SLUG_RE = re.compile(r"^[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?$")
AUTH_STYLES = ("none", "header", "bearer", "query")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")


class VendorIn(BaseModel):
    slug: str
    base_url: str
    auth_style: str = "none"
    auth_name: str | None = None
    api_key: SecretStr | None = None
    min_tls: str = "1.2"
    pin_sha256: list[str] = Field(default_factory=list)
    ca_bundle: str | None = None

    @field_validator("slug")
    @classmethod
    def _slug(cls, v: str) -> str:
        if not SLUG_RE.match(v):
            raise ValueError("slug must be lowercase letters, digits, '-' or '_' (max 64)")
        return v

    @field_validator("pin_sha256")
    @classmethod
    def _pins(cls, v: list[str]) -> list[str]:
        pins = [p.lower().replace(":", "") for p in v]
        for p in pins:
            if not _HEX64.match(p):
                raise ValueError("pin_sha256 entries must be 64 hex characters")
        return pins


def validate_vendor(v: VendorIn) -> None:
    """Raise LGError for rules that block registration."""
    parts = urlsplit(v.base_url)
    if parts.scheme != "https":
        raise LGError(422, "LG-E105", "vendor base_url must use https://")
    if not parts.hostname:
        raise LGError(422, "LG-E105", "vendor base_url has no host")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise LGError(422, "LG-E105", "base_url must not contain credentials, query or fragment")
    if v.min_tls not in ("1.2", "1.3"):
        raise LGError(422, "LG-E106", "min_tls must be 1.2 or 1.3")
    if v.auth_style not in AUTH_STYLES:
        raise LGError(422, "LG-E108", f"auth_style must be one of {AUTH_STYLES}")
    if v.auth_style != "none":
        if v.api_key is None or not v.api_key.get_secret_value():
            raise LGError(422, "LG-E108", "auth_style requires api_key")
        if v.auth_style in ("header", "query") and not v.auth_name:
            raise LGError(422, "LG-E108", "auth_style header/query requires auth_name")
