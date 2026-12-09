"""Contract v15: working notes are anchored inside their own write transaction."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from parallax.capture.notes import NotesStore
from parallax.capture.policy import PathPolicy
from parallax.contracts import ids
from parallax.contracts.notes import NoteSource
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import Checkpoint, Coverage
from parallax.store.connect import connect
from parallax.store.errors import IncompatibleStoreError
from parallax.store.limits import DB_FILENAME
from parallax.store.migrate import MIGRATIONS, migrate
from parallax.store.sqlite import SqliteLedgerStore

KEY = b"k" * 32


def _checkpoint(ledger: SqliteLedgerStore, session_id: str) -> str:
    return ledger.commit_checkpoint(
        Checkpoint("", session_id, 0, None, None, 1, None, (), Coverage.UNKNOWN, None, "")
    ).checkpoint_id


def _paths(tmp_path: Path) -> PathPolicy:
    return PathPolicy(tmp_path, CapturePolicy(), True, KEY)


@pytest.fixture
def work(tmp_path: Path) -> tuple[SqliteLedgerStore, str, str, Path]:
    ledger = SqliteLedgerStore(tmp_path / "home")
    repo = ledger.register_repo(str(tmp_path / "git"), "repo")
    worktree = ledger.register_worktree(repo.repo_id, str(tmp_path / "work"), False)
    task, _attempt = ledger.start_task(repo.repo_id, "goal")
    session = ledger.open_session(
        task.task_id, "claude_code", "1", "ref", worktree.worktree_id, None, None
    )
    return ledger, task.task_id, session.session_id, tmp_path


def _add(ledger: SqliteLedgerStore, task: str, session: str | None, tmp: Path, text: str) -> object:
    return NotesStore(ledger).add(
        task,
        text,
        _paths(tmp),
        source=NoteSource.EXPLICIT,
        author="agent:test",
        session_id=session,
    )


def test_a_note_records_its_sessions_latest_checkpoint_and_the_holder(
    work: tuple[SqliteLedgerStore, str, str, Path],
) -> None:
    ledger, task, session, tmp = work
    with ledger:
        before = _add(ledger, task, session, tmp, "before any checkpoint")
        first = _checkpoint(ledger, session)
        second = _checkpoint(ledger, session)
        after = _add(ledger, task, session, tmp, "after two checkpoints")
        loose = _add(ledger, task, None, tmp, "no session")

        stored = {n.text: n for n in NotesStore(ledger).for_task(task)}

    assert first != second
    assert stored["before any checkpoint"].checkpoint_id is None
    assert stored["before any checkpoint"].holder_session_id_at_commit == session
    assert stored["after two checkpoints"].checkpoint_id == second
    assert stored["after two checkpoints"].holder_generation_at_commit == 0
    assert stored["no session"].checkpoint_id is None
    assert stored["no session"].holder_session_id_at_commit is None
    assert (before, after, loose) is not None


def test_a_displaced_session_records_the_new_holder(
    work: tuple[SqliteLedgerStore, str, str, Path],
) -> None:
    from parallax.contracts.records import TakeoverRequest

    ledger, task, old, tmp = work
    with ledger:
        stop = _checkpoint(ledger, old)
        worktree = ledger.session(old).worktree_id
        new = ledger.open_session(task, "codex", "1", "ref2", worktree, None, None)
        result = ledger.take_over(TakeoverRequest(task, old, stop, stop, 0, new.session_id, stop))
        assert result.ok
        _add(ledger, task, old, tmp, "written late by the old holder")

        [late] = NotesStore(ledger).for_task(task)

    assert late.checkpoint_id == stop
    assert late.holder_session_id_at_commit == new.session_id != late.session_id


def test_upgrading_keeps_old_notes_unplaced(tmp_path: Path) -> None:
    conn = connect(tmp_path / DB_FILENAME)
    migrate(conn, tmp_path / "lock", migrations=MIGRATIONS[:14])
    conn.execute("INSERT INTO repo_registration VALUES ('r','s','g','n',NULL,'now')")
    conn.execute("INSERT INTO task VALUES ('t','r','goal','active',0,NULL,NULL,NULL,'now')")
    conn.execute(
        "INSERT INTO working_note VALUES (?,?,NULL,'explicit',NULL,'author','kept',4,0,0,'then')",
        (ids.new_id(), "t"),
    )
    conn.commit()
    assert "checkpoint_id" not in {r[1] for r in conn.execute("PRAGMA table_info(working_note)")}

    result = migrate(conn, tmp_path / "lock")

    assert result.to_version == 15
    row = conn.execute(
        "SELECT text, checkpoint_id, holder_generation_at_commit, holder_session_id_at_commit "
        "FROM working_note"
    ).fetchone()
    assert tuple(row) == ("kept", None, None, None)
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("UPDATE working_note SET checkpoint_id = 'x'")


def test_a_store_whose_schema_disagrees_with_its_version_is_refused(tmp_path: Path) -> None:
    conn = connect(tmp_path / DB_FILENAME)
    migrate(conn, tmp_path / "lock", migrations=MIGRATIONS[:14])
    conn.execute("UPDATE schema_meta SET value='15' WHERE key='contract_version'")
    conn.commit()
    with pytest.raises(IncompatibleStoreError, match="working note"):
        migrate(conn, tmp_path / "lock")
