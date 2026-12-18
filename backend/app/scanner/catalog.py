"""Load reviewed catalog bytes outside the scanned tree. Never export decrypted keys."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, ConfigDict, SecretStr
from sqlalchemy import select

from app.compiler.schema import Invariants
from app.db.models import License, Vendor
from app.security.vault import hmac_hash

if TYPE_CHECKING:
    from app.state import LGState

DIRECTORY = Path(__file__).resolve().parents[1] / "vendor_catalog"


class Entry(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    vendor: str
    hosts: list[str]
    clients: list[str] = []
    env: list[str] = []
    auth: Literal["none", "query", "header", "bearer"]
    prefixes: list[str] = []


class Catalog(BaseModel):
    hosts: dict[str, str]
    invariants: dict[str, Invariants] = {}
    # Only trusted callers can declare fully qualified redaction functions.
    sanitizers: dict[str, Literal["pii", "secret"]] = {}
    fingerprints: dict[str, str] = {}
    clients: dict[str, str] = {}
    env: dict[str, str] = {}
    prefixes: dict[str, str] = {}

    def add(self, entry: Entry) -> None:
        for field in ("hosts", "clients", "env", "prefixes"):
            mapping = getattr(self, field)
            for key in getattr(entry, field):
                if not key or mapping.setdefault(key, entry.vendor) != entry.vendor:
                    raise ValueError("ambiguous scanner catalog entry")


def fingerprint(secret: SecretStr, value: str) -> str:
    return hmac_hash(secret.get_secret_value(), "scanner\0" + value)


def draft_digest(slug: str, base_url: str) -> str | None:
    if not re.fullmatch(r"[a-z0-9_-]+", slug):
        return None
    path = DIRECTORY / f"{slug}.yaml"
    if not path.is_file():
        return None
    data = path.read_bytes()
    entry = Entry.model_validate(yaml.safe_load(data))
    if entry.vendor == slug and urlsplit(base_url).hostname in entry.hosts:
        return hashlib.sha256(data).hexdigest()
    return None


def reviewed_catalog(state: LGState) -> Catalog:
    catalog = Catalog(hosts={})
    with state.sessions() as session:
        for vendor in session.scalars(select(Vendor)):
            if vendor.encrypted_api_key:
                digest = fingerprint(state.settings.key_hmac_secret,
                                     state.vault.decrypt(vendor.encrypted_api_key))
                catalog.fingerprints[digest] = vendor.slug
        active = select(License).where(License.status == "active", License.approved_by.is_not(None))
        for row in session.scalars(active):
            doc = row.compiled_policy_json
            if not doc or doc.get("vendor") != row.vendor_slug:
                continue
            slug = row.vendor_slug
            catalog.invariants[slug] = Invariants.model_validate(doc["legal_invariants"])
            host = urlsplit(doc["base_url"]).hostname
            if not host or not re.fullmatch(r"[a-z0-9_-]+", slug):
                raise ValueError("invalid approved scanner vendor")
            if catalog.hosts.setdefault(host, slug) != slug:
                raise ValueError("ambiguous scanner host")
            if approved_digest := doc.get("catalog_sha256"):
                data = (DIRECTORY / f"{slug}.yaml").read_bytes()
                if hashlib.sha256(data).hexdigest() != approved_digest:
                    raise ValueError("catalog differs from approved digest")
                entry = Entry.model_validate(yaml.safe_load(data))
                if entry.vendor != slug or host not in entry.hosts:
                    raise ValueError("catalog differs from approved vendor")
                catalog.add(entry)
    return catalog
