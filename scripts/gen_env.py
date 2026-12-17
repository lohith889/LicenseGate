"""Write a local ``.env`` with freshly generated secrets (refuses to overwrite an existing one).

Usage: python scripts/gen_env.py [--path .env]
The file is gitignored. Vendor API keys are not stored here; register them through the admin API
so they are encrypted in the vault.
"""

from __future__ import annotations

import argparse
import secrets
import sys
from pathlib import Path

from cryptography.fernet import Fernet


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--path", default=".env")
    args = parser.parse_args()
    path = Path(args.path)
    if path.exists():
        sys.exit(f"{path} already exists; delete it first if you really want new secrets "
                 "(existing vault entries become unreadable with a new master key)")
    path.write_text(
        "LG_DATABASE_URL=sqlite:///./licensegate.db\n"
        f"LG_MASTER_KEY={Fernet.generate_key().decode()}\n"
        f"LG_KEY_HMAC_SECRET={secrets.token_urlsafe(32)}\n"
        f"LG_ADMIN_TOKEN={secrets.token_urlsafe(32)}\n"
        "LG_DEV_MODE=false\n",
        encoding="utf-8",
    )
    print(f"wrote {path} (keep it private; it is gitignored)")


if __name__ == "__main__":
    main()
