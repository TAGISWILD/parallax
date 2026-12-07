"""Upgrade a frozen copy of the real PR #21 working-notes v6 migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from parallax.contracts import CONTRACT_VERSION, ids
from parallax.store.errors import IncompatibleStoreError
from parallax.store.migrate import MIGRATIONS, migrate, split_statements
from parallax.store.sqlite import SqliteLedgerStore


@pytest.mark.parametrize("version", [6, 9])
def test_main_store_keeps_notes_and_gains_sync(tmp_path: Path, version: int) -> None:
    root = tmp_path / "store"
    root.mkdir(mode=0o700)
    conn = sqlite3.connect(root / "ledger.db", isolation_level=None)
    conn.execute("PRAGMA foreign_keys=ON")
    original = migrate(conn, root / "m.lock", migrations=MIGRATIONS[: 5 if version == 6 else 9])
    conn.execute("BEGIN EXCLUSIVE")
    if version == 6:
        fixture = Path(__file__).parents[2] / "fixtures/migrations/006_working_notes_pr21.sql"
        for statement in split_statements(fixture.read_text()):
            conn.execute(statement)
        conn.execute("UPDATE schema_meta SET value='6' WHERE key='contract_version'")
    repo, task, note = ids.new_id(), ids.new_id(), ids.new_id()
    conn.execute(
        "INSERT INTO repo_registration VALUES (?,?,?,'fixture',NULL,'now')",
        (repo, ids.new_id(), "/fixture/.git"),
    )
    conn.execute(
        "INSERT INTO task(task_id,repo_id,initial_goal,state,created_at) VALUES (?,?,'fixture','active','now')",
        (task, repo),
    )
    conn.execute(
        "INSERT INTO working_note VALUES (?,?,NULL,'explicit',NULL,'author','retained note',13,0,0,'now')",
        (note, task),
    )
    conn.execute("COMMIT")
    conn.close()
    with SqliteLedgerStore(root) as ledger:
        assert ledger.contract_version == CONTRACT_VERSION
        assert ledger.store_id == original.store_id
        assert (
            ledger.conn.execute(
                "SELECT text FROM working_note WHERE note_id=?", (note,)
            ).fetchone()[0]
            == "retained note"
        )
        tables = {
            r[0] for r in ledger.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
        assert {
            "working_note",
            "understanding_revision",
            "transcript_source",
            "transcript_entry",
            "sync_state",
            "projection_cache",
            "outbox",
            "sync_intent",
        } <= tables
        assert not ledger.conn.execute("PRAGMA foreign_key_check").fetchall()


@pytest.mark.parametrize("version", [6, 7])
def test_incompatible_experimental_pr22_store_is_not_relabeled(
    tmp_path: Path, version: int
) -> None:
    root = tmp_path / "old"
    root.mkdir(mode=0o700)
    conn = sqlite3.connect(root / "ledger.db", isolation_level=None)
    migrate(conn, root / "m.lock", migrations=MIGRATIONS[:5])
    fixtures = Path(__file__).parents[2] / "fixtures/migrations"
    for name in ["006_understanding_pr22_legacy.sql"] + (
        ["007_transcripts_pr22_legacy.sql"] if version == 7 else []
    ):
        for statement in split_statements((fixtures / name).read_text()):
            conn.execute(statement)
    conn.execute("UPDATE schema_meta SET value=? WHERE key='contract_version'", (str(version),))
    with pytest.raises(IncompatibleStoreError, match="experimental migration lineage"):
        migrate(conn, root / "m.lock")
    assert conn.execute("SELECT value FROM schema_meta WHERE key='contract_version'").fetchone()[
        0
    ] == str(version)
    assert (
        conn.execute("SELECT name FROM sqlite_master WHERE name='working_note'").fetchone() is None
    )
    conn.close()
