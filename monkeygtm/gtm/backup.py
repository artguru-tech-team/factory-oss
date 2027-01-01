"""Daily copy of the database, outside the repo folder.

The scheduler calls `maybe()` every minute; the first tick of each day makes one consistent copy
(SQLite's online backup, safe while the server writes) and deletes copies older than KEEP_DAYS.
Folder: `GTM_BACKUP_DIR`, else ~/GTMonkey-backups. Secrets (state/secrets/) are never copied.
"""
from __future__ import annotations

import datetime as dt
import os
import sqlite3
from pathlib import Path

from . import db

KEEP_DAYS = 14


def folder() -> Path:
    return Path(os.environ.get("GTM_BACKUP_DIR") or Path.home() / "GTMonkey-backups")


def run(day: dt.date | None = None) -> Path:
    day = day or dt.date.today()
    dest = folder()
    dest.mkdir(parents=True, exist_ok=True)
    out = dest / f"gtm-{day.isoformat()}.db"
    tmp = out.with_suffix(".tmp")
    src = sqlite3.connect(db.DB_PATH, timeout=10)
    try:
        dst = sqlite3.connect(tmp)
        try:
            src.backup(dst)
        finally:
            dst.close()
    finally:
        src.close()
    os.replace(tmp, out)
    for cfg in ("schedule.json", "notify.json"):  # small settings files, no secrets in them
        f = db.STATE / cfg
        if f.is_file():
            (dest / cfg).write_bytes(f.read_bytes())
    cutoff = (day - dt.timedelta(days=KEEP_DAYS)).isoformat()
    for old in dest.glob("gtm-*.db"):
        if old.stem[4:] < cutoff:
            old.unlink(missing_ok=True)
    return out


def last() -> dict | None:
    files = sorted(folder().glob("gtm-*.db")) if folder().is_dir() else []
    if not files:
        return None
    f = files[-1]
    return {"file": str(f), "day": f.stem[4:], "size": f.stat().st_size, "count": len(files)}


def maybe(now: dt.datetime | None = None) -> Path | None:
    """One copy a day. Never raises: a backup problem must not stop the schedule."""
    day = (now or dt.datetime.now()).date()
    try:
        if (folder() / f"gtm-{day.isoformat()}.db").is_file():
            return None
        return run(day)
    except Exception as e:
        try:
            db.log("all", f"Database backup failed: {e}", actor="scheduler", action="run")
        except Exception:
            pass
        return None
