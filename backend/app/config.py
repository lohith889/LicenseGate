"""Runtime settings, read from the environment (prefix ``LG_``) or a gitignored ``.env`` file."""

from __future__ import annotations

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="LG_", env_file=".env", extra="ignore")

    # SQLite is the local default; the deployed stack points this at PostgreSQL.
    database_url: str = "sqlite:///./licensegate.db"

    # Fernet key (urlsafe base64, 32 bytes) encrypting vendor keys at rest. Never stored in the DB.
    master_key: SecretStr
    # Secret for HMAC hashing of virtual keys (and, later, scanner fingerprints).
    key_hmac_secret: SecretStr
    # Bearer token for the admin API until Phase 5 adds users and roles.
    admin_token: SecretStr
    viewer_token: SecretStr | None = None
    reviewer_token: SecretStr | None = None
    # Developers' token: can only issue sandbox (env=dev) keys, nothing else.
    dev_token: SecretStr | None = None
    sandbox_daily_requests: int = Field(default=25, ge=1)
    sandbox_key_days: int = Field(default=7, ge=1, le=30)

    # Dev mode only relaxes the *listener* check in scripts/run_gate.py (plain HTTP on loopback).
    # It never relaxes outbound TLS verification.
    dev_mode: bool = False

    # Contract extraction (offline compiler only; never used on the request path).
    groq_api_key: SecretStr | None = None
    groq_model: str = "openai/gpt-oss-120b"
    # When true, the person who created a draft cannot approve it.
    four_eyes: bool = False

    # When true, a vendor with no active approved policy is refused instead of passed through.
    require_policy: bool = False
    # Services must present a client certificate whose name equals the virtual key's service.
    mtls_required: bool = False
    # Trusted local repository aliases for admin scans. Disabled by default.
    scan_roots: dict[str, str] = {}
    reconciliation_tolerance_pct: float = Field(default=10, ge=0, le=100)

    # How often queued (deferred) requests are retried; 0 turns the background loop off.
    deferred_poll_seconds: float = 30.0

    upstream_timeout_seconds: float = 15.0
    max_request_body_bytes: int = 5_000_000
    max_response_body_bytes: int = 20_000_000
