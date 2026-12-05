"""Consistent SQLite online backups, including committed WAL contents."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from parallax.ops.private import new_file
from parallax.store.sqlite import SqliteLedgerStore


def backup(store: SqliteLedgerStore, destination: Path, timeout_seconds: float = 30) -> Path:
    if timeout_seconds <= 0:
        raise ValueError("backup timeout must be positive")
    deadline = time.monotonic() + timeout_seconds

    def progress(status: int, remaining: int, total: int) -> None:
        if time.monotonic() > deadline:
            raise TimeoutError("backup deadline exceeded; no backup was published")

    with new_file(destination) as temporary, store.read_connection() as source:
        if source.in_transaction:
            raise ValueError("backup cannot start inside an active transaction")
        target = sqlite3.connect(temporary)
        try:
            source.backup(target, pages=128, progress=progress, sleep=0.01)
            if target.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                raise ValueError("backup failed its integrity check")
        finally:
            target.close()
    return destination.expanduser().absolute()
