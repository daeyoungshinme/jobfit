"""Daily SQLite snapshot taken at startup, before migrations run.

`jobfit.db` is the only copy of the user's job-search history and startup
migrations (`ALTER TABLE`, rule-driven re-parses) rewrite it in place, so
`init_db()` snapshots it first. One snapshot per local calendar day — `--reload`
restarts many times a day and would otherwise churn the retention window down
to minutes-old copies. Uses SQLite's online backup API, so it's consistent even
while another connection has the file open.
"""

import logging
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

logger = logging.getLogger("jobfit.backup")

BACKUP_KEEP = 7
BACKUP_DIR_NAME = "backups"
_PREFIX = "jobfit-"


def backup_sqlite_file(db_path: Path, *, keep: int = BACKUP_KEEP, now: datetime | None = None) -> Path | None:
    """Snapshot `db_path` into `<its dir>/backups/` unless today's already exists.

    Returns the new snapshot path, or None when skipped (no/empty DB file, or
    already backed up today). Keeps the newest `keep` snapshots.
    """
    if not db_path.is_file() or db_path.stat().st_size == 0:
        return None
    now = now or datetime.now()
    backup_dir = db_path.parent / BACKUP_DIR_NAME
    backup_dir.mkdir(exist_ok=True)
    if any(backup_dir.glob(f"{_PREFIX}{now:%Y%m%d}-*.db")):
        return None

    target = backup_dir / f"{_PREFIX}{now:%Y%m%d-%H%M%S}.db"
    with closing(sqlite3.connect(db_path)) as src, closing(sqlite3.connect(target)) as dst:
        src.backup(dst)
    logger.info("DB 백업 생성: %s", target)

    # Names sort chronologically (zero-padded timestamp).
    for stale in sorted(backup_dir.glob(f"{_PREFIX}*.db"))[:-keep]:
        stale.unlink()
    return target


def backup_engine_db() -> Path | None:
    """Back up whatever file `app.db.engine` currently points at (read at call
    time so tests can swap in a temp DB); in-memory engines are skipped."""
    from app import db

    database = db.engine.url.database
    if not database or database == ":memory:":
        return None
    try:
        return backup_sqlite_file(Path(database))
    except (OSError, sqlite3.Error):
        # A failed snapshot must not keep the app from starting.
        logger.warning("DB 백업 실패 — 백업 없이 계속 진행합니다.", exc_info=True)
        return None
