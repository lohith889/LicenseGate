from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from scripts.backup_db import backup


def test_backup_copies_data_and_passes_integrity(tmp_path: Path) -> None:
    db = tmp_path / "lg.db"
    with sqlite3.connect(db) as c:
        c.execute("create table t (v text)")
        c.execute("insert into t values ('row')")
    out = backup(db, tmp_path / "backups")
    assert out.parent == tmp_path / "backups" and out.suffix == ".db"
    with sqlite3.connect(out) as c:
        assert c.execute("select v from t").fetchall() == [("row",)]


def test_backup_of_a_missing_database_fails(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        backup(tmp_path / "nope.db", tmp_path / "backups")
