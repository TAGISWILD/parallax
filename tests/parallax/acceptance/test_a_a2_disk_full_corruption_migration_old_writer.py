"""v5 §11 · A/A2 · Disk full, corruption, migration, old writer (store side).

Required observation: explicit mutations report failure, optional ingestion stops,
incompatible writes are rejected. (Backup and documented recovery are P2 ops.)
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

from parallax.capture.ingest import ingest_hook
from parallax.contracts import CONTRACT_VERSION
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.store import IncompatibleStoreError
from parallax.store.errors import CorruptStoreError, StoreFullError
from parallax.store.limits import DB_FILENAME
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.acceptance.conftest import Capture


def _full_store(root: Path) -> SqliteLedgerStore:
    store = SqliteLedgerStore(root, mode="hook")
    pages = store.conn.execute("PRAGMA page_count").fetchone()[0]
    store.conn.execute(f"PRAGMA max_page_count = {pages}")
    return store


def test_disk_full_explicit_mutation_reports_failure(capture: Capture) -> None:
    store = _full_store(capture.root)
    repo_id = store.task(capture.task_id).repo_id
    with pytest.raises(StoreFullError):
        for n in range(200):
            store.start_task(repo_id, "x" * 4000 + str(n))
    store.close()


def test_disk_full_stops_optional_ingestion_without_affecting_agent(capture: Capture) -> None:
    capture.hook("SessionStart")
    big: dict[str, Any] = {"tool_name": "Bash", "tool_input": {"command": "echo " + "y" * 50}}
    results = [
        ingest_hook(
            "PostToolUse",
            capture.payload("PostToolUse", **big),
            store_factory=lambda: _full_store(capture.root),
            policy=CapturePolicy(),
            background=False,
        )
        for _ in range(200)
    ]
    assert results[-1].status == "store_error"  # ingestion stops, nothing raised
    with capture.store() as store:
        assert store.task(capture.task_id).initial_goal  # required history intact


def test_corrupt_database_is_reported_and_hooks_survive(capture: Capture) -> None:
    db = capture.root / DB_FILENAME
    for suffix in ("-wal", "-shm"):
        db.with_name(db.name + suffix).unlink(missing_ok=True)
    db.write_bytes(b"this is not a sqlite database" * 100)
    with pytest.raises(CorruptStoreError):
        SqliteLedgerStore(capture.root)
    assert capture.hook("Stop").status == "store_error"


def test_old_writer_is_rejected_new_store_readable(capture: Capture) -> None:
    with sqlite3.connect(capture.root / DB_FILENAME) as conn:
        conn.execute(
            "UPDATE schema_meta SET value = ? WHERE key = 'contract_version'",
            (CONTRACT_VERSION + 1,),
        )
    with pytest.raises(IncompatibleStoreError):
        SqliteLedgerStore(capture.root)
    assert capture.hook("Stop").status == "store_error"  # capture stops writing
    with SqliteLedgerStore(capture.root, read_only=True) as store:
        assert store.task(capture.task_id).initial_goal == "Fix the login redirect"


def test_open_writer_stops_after_another_client_upgrades(capture: Capture) -> None:
    with capture.store() as store:
        repo_id = store.task(capture.task_id).repo_id
        with sqlite3.connect(capture.root / DB_FILENAME) as other:
            other.execute(
                "UPDATE schema_meta SET value = ? WHERE key = 'contract_version'",
                (CONTRACT_VERSION + 1,),
            )
        with pytest.raises(IncompatibleStoreError):
            store.start_task(repo_id, "written by an old client")
        assert [t.initial_goal for t in store.tasks(repo_id)] == ["Fix the login redirect"]
