from __future__ import annotations

import logging

import pytest
from cryptography.fernet import Fernet

from app.security.redaction import REDACTOR, VIRTUAL_KEY_RE, Redactor, install_log_redaction
from app.security.vault import Vault, VaultError, hmac_hash, key_prefix, new_virtual_key


def test_encrypt_round_trip_and_ciphertext_hides_key() -> None:
    v = Vault(Fernet.generate_key().decode())
    token = v.encrypt("vendor-secret-123")
    assert b"vendor-secret-123" not in token
    assert v.decrypt(token) == "vendor-secret-123"


def test_wrong_master_key_cannot_decrypt() -> None:
    token = Vault(Fernet.generate_key().decode()).encrypt("vendor-secret-123")
    with pytest.raises(VaultError):
        Vault(Fernet.generate_key().decode()).decrypt(token)


def test_invalid_master_key_rejected() -> None:
    with pytest.raises(VaultError):
        Vault("not-a-fernet-key")


def test_hmac_is_stable_and_secret_dependent() -> None:
    assert hmac_hash("s1", "k") == hmac_hash("s1", "k")
    assert hmac_hash("s1", "k") != hmac_hash("s2", "k")


def test_virtual_key_shape() -> None:
    key = new_virtual_key("prod", "checkout")
    assert VIRTUAL_KEY_RE.fullmatch(key)
    assert key_prefix(key) == "lg_prod_checkout"
    assert new_virtual_key("prod", "checkout") != key


@pytest.mark.parametrize("env,service", [("qa", "x"), ("prod", "Bad_Name"), ("prod", "")])
def test_virtual_key_rejects_bad_input(env: str, service: str) -> None:
    with pytest.raises(ValueError):
        new_virtual_key(env, service)


def test_redactor_masks_virtual_keys_and_registered_secrets() -> None:
    r = Redactor()
    key = new_virtual_key("dev", "search-service")
    r.register("sk_live_abcdef123456")
    out = r.redact(f"key={key} vendor=sk_live_abcdef123456")
    assert key not in out and "sk_live_abcdef123456" not in out
    assert "lg_dev_search-service_***" in out


def test_short_values_are_not_registered() -> None:
    r = Redactor()
    r.register("abc")
    assert r.redact("abc") == "abc"


def test_log_filter_redacts(caplog: pytest.LogCaptureFixture) -> None:
    install_log_redaction()
    REDACTOR.register("very-secret-vendor-key")
    logger = logging.getLogger("licensegate.test")
    with caplog.at_level(logging.INFO):
        logger.info("calling with %s", "very-secret-vendor-key")
    assert "very-secret-vendor-key" not in caplog.text
