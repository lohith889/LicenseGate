"""Copy the SQLite database to a timestamped file and check the copy.

Usage: python scripts/backup_db.py [--db licensegate.db] [--out backups]

Uses SQLite's online backup, so the gate can keep running. The copy contains encrypted vendor
keys, hashed virtual keys and the audit chain, so treat it like the database itself. It does NOT
contain the master key (LG_MASTER_KEY); without that key the vendor keys cannot be decrypted.
Store the master key separately. Prints the path and the integrity result; never key material.
"""

from __future__ import annotations

import argparse
import sqlite3
import sys
from datetime import UTC, datetime
from pathlib import Path


def backup(db: Path, out_dir: Path) -> Path:
    if not db.is_file():
        raise SystemExit(f"database not found: {db}")
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / f"{db.stem}-{datetime.now(UTC):%Y%m%dT%H%M%SZ}.db"
    with sqlite3.connect(db) as src, sqlite3.connect(target) as dst:
        src.backup(dst)
    with sqlite3.connect(target) as check:
        result = check.execute("pragma integrity_check").fetchone()[0]
    if result != "ok":
        target.unlink()
        raise SystemExit(f"backup failed the integrity check: {result}")
    return target


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="licensegate.db")
    ap.add_argument("--out", default="backups")
    args = ap.parse_args()
    path = backup(Path(args.db), Path(args.out))
    print(f"backup written: {path} (integrity ok)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
