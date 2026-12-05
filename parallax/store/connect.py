"""SQLite connection settings for the local store (P1 S01; v5 §9).

Connections run in autocommit mode (``isolation_level=None``): every write
transaction is an explicit ``BEGIN IMMEDIATE`` / ``BEGIN EXCLUSIVE`` so that its
scope is visible in code and never spans network or model calls.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

from parallax.store.errors import StoreError
from parallax.store.limits import BUSY_TIMEOUT_MS, WAL_CHECKPOINT_BYTES, Mode

_WAL_RETRY_S = 0.005


def _enable_wal(conn: sqlite3.Connection, busy_ms: int) -> str:
    """Switch to WAL (persistent, so usually already done).

    SQLite does not run the busy handler when several connections switch a new
    database's journal mode at once, so retry that one pragma until the deadline.
    """
    current = str(conn.execute("PRAGMA journal_mode").fetchone()[0]).lower()
    if current == "wal":
        return current
    deadline = time.monotonic() + busy_ms / 1000
    while True:
        try:
            return str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]).lower()
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc) or time.monotonic() >= deadline:
                raise
            time.sleep(_WAL_RETRY_S)


def _apply_pragmas(conn: sqlite3.Connection, mode: Mode, *, read_only: bool) -> None:
    busy = BUSY_TIMEOUT_MS[mode]
    conn.execute(f"PRAGMA busy_timeout = {int(busy)}")
    conn.execute("PRAGMA foreign_keys = ON")
    if read_only:
        return
    journal = _enable_wal(conn, busy)
    if journal != "wal":
        raise StoreError(
            f"the store could not switch to WAL journaling (got {journal!r}); "
            "the filesystem may not support it"
        )
    conn.execute("PRAGMA synchronous = NORMAL")
    page_size = int(conn.execute("PRAGMA page_size").fetchone()[0])
    conn.execute(f"PRAGMA wal_autocheckpoint = {WAL_CHECKPOINT_BYTES // page_size}")
    conn.execute(f"PRAGMA journal_size_limit = {WAL_CHECKPOINT_BYTES}")


def connect(path: Path, mode: Mode = "cli", *, read_only: bool = False) -> sqlite3.Connection:
    """Open the store database with the Parallax connection settings."""
    if read_only:
        if not path.is_file():
            raise StoreError(f"no Parallax store at {path}")
        conn = sqlite3.connect(
            path.as_uri() + "?mode=ro",
            uri=True,
            isolation_level=None,
            timeout=BUSY_TIMEOUT_MS[mode] / 1000,
            check_same_thread=False,
        )
    else:
        conn = sqlite3.connect(
            str(path),
            isolation_level=None,
            timeout=BUSY_TIMEOUT_MS[mode] / 1000,
            check_same_thread=False,  # SqliteLedgerStore serialises access with its own lock
        )
    try:
        _apply_pragmas(conn, mode, read_only=read_only)
    except BaseException:
        conn.close()
        raise
    return conn
