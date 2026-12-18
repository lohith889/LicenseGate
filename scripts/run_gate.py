"""Start the LicenseGate proxy and admin API.

TLS is required. Plain HTTP is allowed only when ``LG_DEV_MODE=true`` *and* the bind address is
loopback; anything else is refused. This affects only the listener; outbound vendor calls are
always verified TLS.

Usage (PowerShell or bash, from the repository root):
    python scripts/run_gate.py --cert deploy/ca/gate.lg.localhost.pem \
        --key deploy/ca/gate.lg.localhost-key.pem [--host 127.0.0.1] [--port 8443]
"""

from __future__ import annotations

import argparse
import ipaddress
import os
import ssl
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "backend"))


class ListenerConfigError(Exception):
    pass


def check_listener(host: str, cert: str | None, key: str | None, dev_mode: bool) -> bool:
    """Return True when TLS will be used; raise when the configuration is not allowed."""
    if cert and key:
        for p in (cert, key):
            if not Path(p).is_file():
                raise ListenerConfigError(f"file not found: {p}")
        return True
    if cert or key:
        raise ListenerConfigError("both --cert and --key are required for TLS")
    try:
        loopback = host == "localhost" or ipaddress.ip_address(host).is_loopback
    except ValueError:
        loopback = False
    if dev_mode and loopback:
        return False
    raise ListenerConfigError(
        "refusing to start without TLS (plain HTTP needs LG_DEV_MODE=true and a loopback host)")


def main() -> None:
    import uvicorn

    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--cert")
    parser.add_argument("--key")
    parser.add_argument("--client-ca", help="local CA certificate; enables mTLS for services")
    args = parser.parse_args()
    dev_mode = os.environ.get("LG_DEV_MODE", "").lower() in ("1", "true", "yes")
    try:
        tls = check_listener(args.host, args.cert, args.key, dev_mode)
    except ListenerConfigError as exc:
        sys.exit(f"run_gate: {exc}")
    if not tls:
        print("run_gate: DEV MODE, plain HTTP on loopback only", file=sys.stderr)
    mtls_required = os.environ.get("LG_MTLS_REQUIRED", "").lower() in ("1", "true", "yes")
    if mtls_required and not (tls and args.client_ca):
        sys.exit("run_gate: LG_MTLS_REQUIRED needs TLS and --client-ca")
    extra: dict[str, object] = {}
    if args.client_ca:
        from app.security.mtls import MTLSProtocol
        # Optional at the handshake so the browser console still works; the proxy route
        # refuses callers without a valid certificate when LG_MTLS_REQUIRED is set.
        extra = {"ssl_ca_certs": args.client_ca, "ssl_cert_reqs": ssl.CERT_OPTIONAL,
                 "http": MTLSProtocol}
    uvicorn.run("app.main:create_app", factory=True, host=args.host, port=args.port,
                ssl_certfile=args.cert if tls else None, ssl_keyfile=args.key if tls else None,
                **extra)


if __name__ == "__main__":
    main()
