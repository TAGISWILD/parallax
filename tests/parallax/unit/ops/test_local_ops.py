from __future__ import annotations

import json
import os
import sqlite3
import sys
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from parallax.contracts import CONTRACT_VERSION, clock
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import CapturedEvent, EventKind, TaskState
from parallax.contracts.store import IncompatibleStoreError
from parallax.handoff.packet import PacketBuilder
from parallax.handoff.resume import ResumeService
from parallax.ops import diskfull, doctor
from parallax.ops.backup import backup
from parallax.ops.export import _document, _parse, export_task, import_task
from parallax.ops.retention import pin, prune
from parallax.store.errors import StoreFullError
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.unit.handoff.test_packet_render import make_world


@pytest.fixture
def store(tmp_path: Path) -> Any:
    with SqliteLedgerStore(tmp_path / "ledger") as store:
        yield store


def test_online_backup_contains_committed_wal_and_never_overwrites(
    store: SqliteLedgerStore, tmp_path: Path
) -> None:
    world = make_world(store)
    dest = tmp_path / "backups" / "safe.db"
    backup(store, dest)
    with sqlite3.connect(dest) as conn:
        assert conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT task_id FROM task").fetchone()[0] == world.selection.task_id
    before = dest.read_bytes()
    with pytest.raises(FileExistsError):
        backup(store, dest)
    assert dest.read_bytes() == before
    assert not list(dest.parent.glob(".parallax-*"))
    if sys.platform != "win32":
        assert dest.stat().st_mode & 0o777 == 0o600
        assert dest.parent.stat().st_mode & 0o777 == 0o700


def test_backup_timeout_publishes_nothing(
    store: SqliteLedgerStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_world(store)
    times = iter([0.0, 100.0])
    monkeypatch.setattr("parallax.ops.backup.time.monotonic", lambda: next(times))
    dest = tmp_path / "timeout.db"
    with pytest.raises(TimeoutError):
        backup(store, dest, timeout_seconds=1)
    assert not dest.exists()
    assert not list(tmp_path.glob(".parallax-*"))


def test_import_is_independent_uncertain_and_retains_original_failure(
    store: SqliteLedgerStore,
) -> None:
    world = make_world(store)
    task = store.task(world.selection.task_id)
    session = store.session(world.selection.selected_checkpoint.session_id)
    raw = export_task(store, task.task_id, CapturePolicy())
    imported_ids = [
        import_task(store, raw, task.repo_id, session.worktree_id, CapturePolicy())
        for _ in range(2)
    ]
    assert len(set(imported_ids)) == 2
    assert store.task(task.task_id) == task
    for tid in imported_ids:
        child = store.task(tid)
        assert child.parent_task_id is not None and child.parent_task_id != task.task_id
        assert store.task(child.parent_task_id).state is TaskState.ABANDONED
        assert child.holder_session_id is None and child.holder_generation == 0
        packet = PacketBuilder(store).build(ResumeService(store).select(tid), None)
        assert "lineage_unknown" in packet.labels
        assert packet.actions[0].action.test is not None
        test = packet.actions[0].action.test
        assert test.outcome.value == "failed" and test.exit_code == 1
        assert test.observation_id is None
        assert world.source.observation_id in test.environment_summary
        assert (store.root / "imports" / f"{tid}.pxl").exists()


def test_export_without_checkpoint_and_unicode_safe_output(store: SqliteLedgerStore) -> None:
    repo = store.register_repo("/none/.git", "repo")
    wt = store.register_worktree(repo.repo_id, "/none", False)
    task, _ = store.start_task(repo.repo_id, "goal\u202e\x1b[31m")
    raw = export_task(store, task.task_id, CapturePolicy())
    assert b"\\u202e" in raw and b"\x1b" not in raw
    imported = import_task(store, raw, repo.repo_id, wt.worktree_id, CapturePolicy())
    assert store.task(imported).initial_goal == task.initial_goal


def test_excluded_blocks_and_their_digests_do_not_survive_archive(store: SqliteLedgerStore) -> None:
    world = make_world(store)
    cp = world.selection.selected_checkpoint
    assert cp.actions[0].test is not None
    private_test = replace(
        cp.actions[0].test, scope="Secrets/prod.env", command_digest="sha256:" + "a" * 64
    )
    store.commit_checkpoint(
        replace(cp, checkpoint_id="", actions=(replace(cp.actions[0], test=private_test),))
    )
    raw = export_task(store, world.selection.task_id, CapturePolicy(exclude_globs=("secrets/**",)))
    assert b"Secrets/prod.env" not in raw
    assert private_test is not None and private_test.command_digest.encode() not in raw
    assert len(_parse(raw)["selected"]["actions"]) == 1  # original public failure remains


@pytest.mark.parametrize("change", ["checksum", "version", "timestamp", "extra"])
def test_invalid_archive_rejected_before_any_write(store: SqliteLedgerStore, change: str) -> None:
    world = make_world(store)
    task = store.task(world.selection.task_id)
    session = store.session(world.selection.selected_checkpoint.session_id)
    raw = export_task(store, task.task_id, CapturePolicy())
    doc = json.loads(raw)
    if change == "checksum":
        doc["payload"]["goal"] = "tampered"
    elif change == "version":
        doc["version"] = 2
    elif change == "extra":
        doc["extra"] = True
    else:
        doc["payload"]["requests"][0]["recorded_at"] = 42
        doc = json.loads(_document(doc["payload"]))
    before = len(store.tasks(task.repo_id, states=list(TaskState)))
    with pytest.raises(ValueError):
        import_task(
            store, json.dumps(doc).encode(), task.repo_id, session.worktree_id, CapturePolicy()
        )
    assert len(store.tasks(task.repo_id, states=list(TaskState))) == before
    assert not (store.root / "imports").exists()


def test_failed_import_cleans_own_archive_and_preserves_tasks(store: SqliteLedgerStore) -> None:
    world = make_world(store)
    task = store.task(world.selection.task_id)
    session = store.session(world.selection.selected_checkpoint.session_id)
    raw = export_task(store, task.task_id, CapturePolicy())
    with sqlite3.connect(store.path) as conn:
        conn.execute(
            "UPDATE schema_meta SET value=? WHERE key='contract_version'", (CONTRACT_VERSION + 1,)
        )
    with pytest.raises(IncompatibleStoreError):
        import_task(store, raw, task.repo_id, session.worktree_id, CapturePolicy())
    assert not list((store.root / "imports").glob("*.pxl"))
    assert len(store.tasks(task.repo_id, states=list(TaskState))) == 1


def test_retention_preserves_active_checkpointed_and_pinned_history(
    store: SqliteLedgerStore, fake_clock: clock.FakeClock
) -> None:
    world = make_world(store)
    task = store.task(world.selection.task_id)
    wt = store.session(world.selection.selected_checkpoint.session_id).worktree_id
    pin(store, task.task_id, world.selection.selected_checkpoint.checkpoint_id)
    store.set_task_state(task.task_id, TaskState.COMPLETED)
    optional_task, _ = store.start_task(task.repo_id, "closed optional")
    active_task, _ = store.start_task(task.repo_id, "active")
    sessions = [
        store.open_session(t.task_id, "fixture", "1", None, wt, None, None)
        for t in (optional_task, active_task)
    ]
    for session in sessions:
        store.ingest(
            CapturedEvent(
                session.session_id, EventKind.TOOL_COMPLETED, "event", None, clock.now(), {}
            )
        )
    store.set_task_state(optional_task.task_id, TaskState.ABANDONED)
    fake_clock.advance(timedelta(days=40))
    assert prune(store)["candidate_events"] == 1
    assert len(store.events(sessions[0].session_id)) == 1
    assert prune(store, apply=True)["deleted_events"] == 1
    assert not store.events(sessions[0].session_id)
    assert store.coverage(sessions[0].session_id)[0].value == "known_loss"
    assert store.gaps(sessions[0].session_id)[0].reason == "retention_removed_optional_events"
    assert store.events(sessions[1].session_id)
    assert store.checkpoints(world.selection.selected_checkpoint.session_id)
    assert store.events(world.selection.selected_checkpoint.session_id)
    assert prune(store, apply=True)["deleted_events"] == 0


def test_share_safe_diagnostics_and_optional_disk_guard(
    store: SqliteLedgerStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    world = make_world(store)
    result = doctor.report(store)
    text = json.dumps(result)
    assert str(store.root) not in text and world.selection.task_id not in text
    assert "Fix the login" not in text and result["integrity_ok"]
    # A simple namespace matches disk_usage's public free attribute on all platforms.
    from types import SimpleNamespace

    monkeypatch.setattr(
        "parallax.ops.diskfull.shutil.disk_usage", lambda _: SimpleNamespace(free=0)
    )
    assert diskfull.optional(store, lambda: pytest.fail("must not ingest on low disk")) is None
    monkeypatch.setattr(
        "parallax.ops.diskfull.shutil.disk_usage", lambda _: SimpleNamespace(free=10**12)
    )

    def full() -> None:
        raise StoreFullError("full")

    assert diskfull.optional(store, full) is None

    def invalid() -> None:
        raise ValueError("not disk full")

    with pytest.raises(ValueError):
        diskfull.optional(store, invalid)


def test_manual_recovery_uses_verified_snapshot_without_claiming_later_history(
    store: SqliteLedgerStore, tmp_path: Path
) -> None:
    from parallax.store.errors import CorruptStoreError
    from parallax.store.limits import DB_FILENAME

    world = make_world(store)
    checkpoint = world.selection.selected_checkpoint
    recovery_root = tmp_path / "manual-recovery"
    backup(store, recovery_root / DB_FILENAME)
    later = store.commit_checkpoint(replace(checkpoint, checkpoint_id=""))
    assert later.checkpoint_id != checkpoint.checkpoint_id
    damaged_path = store.path
    store.close()  # Never alter the database while clients are open.
    damaged_path.write_bytes(b"fixture damaged database")
    with pytest.raises(CorruptStoreError):
        SqliteLedgerStore(damaged_path.parent, read_only=True)
    with SqliteLedgerStore(recovery_root) as recovered:
        selected = ResumeService(recovered).select(world.selection.task_id)
        assert selected.selected_checkpoint.checkpoint_id == checkpoint.checkpoint_id
        assert len(recovered.checkpoints(checkpoint.session_id)) == 1
        source = selected.source_session
        successor = recovered.open_session(
            source.task_id, "manual", "1", "recovery", source.worktree_id, None, None
        )
        assert ResumeService(recovered).take_over(selected, successor.session_id).result.ok
        assert recovered.task(source.task_id).current_checkpoint_id != later.checkpoint_id
    assert damaged_path.read_bytes() == b"fixture damaged database"


def test_private_publication_syncs_writable_descriptor_without_changing_content(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.ops.private import write_new

    original = os.fsync
    synced = []

    def require_writable(fd: int) -> None:
        # A zero-byte write checks descriptor access without altering bytes. This
        # enforces the access Windows _commit needs, including on POSIX runners.
        os.write(fd, b"")
        original(fd)
        synced.append(fd)

    monkeypatch.setattr("parallax.ops.private.os.fsync", require_writable)
    destination = tmp_path / "archive.pxl"
    write_new(destination, b"complete archive\n")
    assert destination.read_bytes() == b"complete archive\n"
    assert len(synced) == 2
    assert not list(tmp_path.glob(".parallax-*"))
