"""시작 시 하루 1회 SQLite 스냅샷 (`app/backup.py`)."""

import sqlite3
from contextlib import closing
from datetime import datetime

from sqlalchemy import create_engine

from app import backup
from app import db as db_module


def _make_db(path):
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE t (v TEXT)")
        conn.execute("INSERT INTO t VALUES ('보존')")
        conn.commit()


def test_backup_copies_contents(tmp_path):
    db_path = tmp_path / "jobfit.db"
    _make_db(db_path)

    target = backup.backup_sqlite_file(db_path, now=datetime(2026, 12, 8, 9, 30, 0))

    assert target == tmp_path / "backups" / "jobfit-20261208-093000.db"
    with closing(sqlite3.connect(target)) as conn:
        assert conn.execute("SELECT v FROM t").fetchall() == [("보존",)]


def test_backup_once_per_day(tmp_path):
    db_path = tmp_path / "jobfit.db"
    _make_db(db_path)

    assert backup.backup_sqlite_file(db_path, now=datetime(2026, 12, 8, 9, 0, 0)) is not None
    assert backup.backup_sqlite_file(db_path, now=datetime(2026, 12, 8, 18, 0, 0)) is None
    assert backup.backup_sqlite_file(db_path, now=datetime(2026, 12, 9, 9, 0, 0)) is not None


def test_backup_keeps_newest_n(tmp_path):
    db_path = tmp_path / "jobfit.db"
    _make_db(db_path)

    for day in range(1, 6):
        backup.backup_sqlite_file(db_path, keep=3, now=datetime(2026, 12, day, 9, 0, 0))

    names = sorted(p.name for p in (tmp_path / "backups").iterdir())
    assert names == ["jobfit-20261203-090000.db", "jobfit-20261204-090000.db", "jobfit-20261205-090000.db"]


def test_backup_skips_missing_or_empty_file(tmp_path):
    assert backup.backup_sqlite_file(tmp_path / "none.db") is None
    empty = tmp_path / "empty.db"
    empty.touch()
    assert backup.backup_sqlite_file(empty) is None
    assert not (tmp_path / "backups").exists()


def test_backup_engine_db_skips_in_memory(monkeypatch):
    monkeypatch.setattr(db_module, "engine", create_engine("sqlite://"))
    assert backup.backup_engine_db() is None


def test_backup_engine_db_uses_current_engine_file(monkeypatch, tmp_path):
    db_path = tmp_path / "jobfit.db"
    _make_db(db_path)
    monkeypatch.setattr(db_module, "engine", create_engine(f"sqlite:///{db_path}"))

    target = backup.backup_engine_db()

    assert target is not None and target.parent == tmp_path / "backups"


def test_backup_failure_does_not_block_startup(monkeypatch, tmp_path):
    db_path = tmp_path / "jobfit.db"
    _make_db(db_path)
    monkeypatch.setattr(db_module, "engine", create_engine(f"sqlite:///{db_path}"))

    def boom(*_args, **_kwargs):
        raise OSError("디스크 가득 참")

    monkeypatch.setattr(backup, "backup_sqlite_file", boom)
    assert backup.backup_engine_db() is None
