"""Create a local certificate authority and server certificates for the LicenseGate hosts.

Usage:
    python scripts/make_local_ca.py [--out deploy/ca] [--host gate.lg.localhost ...]

Writes (all gitignored under deploy/ca/):
    root-ca.pem / root-ca-key.pem     the local CA (install root-ca.pem in the OS trust store)
    <host>.pem / <host>-key.pem       a server certificate per host, signed by the CA

Private keys are written with owner-only permissions where the OS supports it. Never commit them.
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import os
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

DEFAULT_HOSTS = ["gate.lg.localhost", "app.lg.localhost", "console.lg.localhost"]


def _write_key(path: Path, key: ec.EllipticCurvePrivateKey) -> None:
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM,
                                       serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass


def make_ca(out: Path, days: int = 825) -> tuple[x509.Certificate, ec.EllipticCurvePrivateKey]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "LicenseGate Local CA")])
    now = dt.datetime.now(dt.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=days))
            .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
            .add_extension(x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=True,
                                         content_commitment=False, key_encipherment=False,
                                         data_encipherment=False, key_agreement=False,
                                         encipher_only=False, decipher_only=False), critical=True)
            .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                           critical=False)
            .sign(key, hashes.SHA256()))
    out.mkdir(parents=True, exist_ok=True)
    (out / "root-ca.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    _write_key(out / "root-ca-key.pem", key)
    return cert, key


def make_leaf(out: Path, host: str, ca_cert: x509.Certificate, ca_key: ec.EllipticCurvePrivateKey,
              *, client: bool = False, days: int = 397) -> Path:
    key = ec.generate_private_key(ec.SECP256R1())
    now = dt.datetime.now(dt.UTC)
    sans: list[x509.GeneralName] = [x509.DNSName(host)]
    if host == "localhost" or host.endswith(".localhost"):
        sans += [x509.DNSName("localhost"), x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
    usage = [ExtendedKeyUsageOID.CLIENT_AUTH] if client else [ExtendedKeyUsageOID.SERVER_AUTH]
    cert = (x509.CertificateBuilder()
            .subject_name(x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, host)]))
            .issuer_name(ca_cert.subject).public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=days))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .add_extension(x509.ExtendedKeyUsage(usage), critical=False)
            .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(ca_key.public_key()),
                           critical=False)
            .sign(ca_key, hashes.SHA256()))
    cert_path = out / f"{host}.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    _write_key(out / f"{host}-key.pem", key)
    return cert_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="deploy/ca")
    parser.add_argument("--host", action="append", dest="hosts")
    parser.add_argument("--client", action="append", dest="clients",
                        help="issue a client certificate for this service name (repeatable)")
    args = parser.parse_args()
    out = Path(args.out)
    ca_cert, ca_key = make_ca(out)
    for host in args.hosts or DEFAULT_HOSTS:
        print("issued", make_leaf(out, host, ca_cert, ca_key))
    for service in args.clients or []:
        print("issued client", make_leaf(out, service, ca_cert, ca_key, client=True))
    print("CA certificate:", out / "root-ca.pem", "(install it in the OS trust store)")


if __name__ == "__main__":
    main()
