"""Issue missing TableTonight identities from the existing local CA."""
from pathlib import Path

from apps.tabletonight.gate import SERVICES
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from scripts.make_local_ca import make_leaf


def main() -> None:
    folder = Path("deploy/ca")
    ca = x509.load_pem_x509_certificate((folder / "root-ca.pem").read_bytes())
    key = serialization.load_pem_private_key((folder / "root-ca-key.pem").read_bytes(), None)
    if not isinstance(key, ec.EllipticCurvePrivateKey) or key.public_key() != ca.public_key():
        raise SystemExit("Local CA certificate and signing key must match")
    for name in sorted(set(SERVICES.values())):
        cert = folder / f"{name}.pem"
        private = folder / f"{name}-key.pem"
        if cert.exists() != private.exists():
            raise SystemExit(f"Incomplete identity for {name}")
        if not cert.exists():
            make_leaf(folder, name, ca, key, client=True)
            print("Issued", name)


if __name__ == "__main__":
    main()
