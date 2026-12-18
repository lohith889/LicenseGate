"""Vendor key encryption and virtual key hashing.

Vendor keys must be *encrypted* (the proxy needs them back to call the vendor).
Virtual keys are only *hashed*: the proxy compares, it never needs the original.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import string

from cryptography.fernet import Fernet, InvalidToken

from app.security.redaction import REDACTOR

ENVIRONMENTS = ("dev", "staging", "prod")
PRIORITIES = ("critical", "standard", "batch")
SERVICE_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,38}[a-z0-9])?$")
_KEY_ALPHABET = string.ascii_letters + string.digits
_KEY_RANDOM_LEN = 32


class VaultError(Exception):
    pass


class Vault:
    def __init__(self, master_key: str) -> None:
        try:
            self._fernet = Fernet(master_key.encode())
        except (ValueError, TypeError) as exc:
            raise VaultError("LG_MASTER_KEY is not a valid Fernet key") from exc

    def encrypt(self, plaintext: str) -> bytes:
        REDACTOR.register(plaintext)
        return self._fernet.encrypt(plaintext.encode())

    def seal(self, data: bytes) -> bytes:
        """Encrypt arbitrary data (not a credential, so it is not added to the redactor)."""
        return self._fernet.encrypt(data)

    def unseal(self, token: bytes) -> bytes:
        try:
            return self._fernet.decrypt(token)
        except InvalidToken as exc:
            raise VaultError("sealed data cannot be decrypted with the current master key") from exc

    def decrypt(self, token: bytes) -> str:
        try:
            value = self._fernet.decrypt(token).decode()
        except InvalidToken as exc:
            raise VaultError(
                "stored vendor key cannot be decrypted with the current master key"
            ) from exc
        REDACTOR.register(value)
        return value


def hmac_hash(secret: str, value: str) -> str:
    return hmac.new(secret.encode(), value.encode(), hashlib.sha256).hexdigest()


def new_virtual_key(env: str, service: str) -> str:
    if env not in ENVIRONMENTS:
        raise ValueError(f"env must be one of {ENVIRONMENTS}")
    if not SERVICE_RE.match(service):
        raise ValueError("service must be 1-40 chars of lowercase letters, digits and hyphens")
    random_part = "".join(secrets.choice(_KEY_ALPHABET) for _ in range(_KEY_RANDOM_LEN))
    return f"lg_{env}_{service}_{random_part}"


def key_prefix(virtual_key: str) -> str:
    """The non-secret part shown in the console, e.g. ``lg_prod_checkout``."""
    return virtual_key.rsplit("_", 1)[0]
