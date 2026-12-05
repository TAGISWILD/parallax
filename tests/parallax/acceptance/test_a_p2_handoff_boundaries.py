"""P2 acceptance boundaries. No live adapter or evaluation qualification implied."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path

import pytest

from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import ActionOutcome, EventKind, Outcome
from parallax.contracts.store import InMemoryLedgerStore, LedgerStore
from parallax.handoff.packet import PacketBuilder
from parallax.handoff.resume import ResumeService
from parallax.ops.export import export_task, import_task
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.unit.handoff.test_packet_render import make_world


@pytest.fixture(params=["memory", "sqlite"])
def ledger(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[LedgerStore]:
    store = (
        InMemoryLedgerStore()
        if request.param == "memory"
        else SqliteLedgerStore(tmp_path / "ledger")
    )
    try:
        yield store
    finally:
        if isinstance(store, SqliteLedgerStore):
            store.close()


def test_a_delayed_hook_after_takeover_cannot_replace_holder_or_inherit_actions(
    ledger: LedgerStore,
) -> None:
    world = make_world(ledger)
    selection = world.selection
    source = selection.source_session
    successor = ledger.open_session(
        source.task_id, "codex", "0.162", None, source.worktree_id, None, None
    )
    assert ResumeService(ledger).take_over(selection, successor.session_id).result.ok
    late = ledger.commit_checkpoint(
        replace(
            selection.selected_checkpoint,
            checkpoint_id="",
            actions=(ActionOutcome(EventKind.FILE_EDITED, "late.py", Outcome.OK, None),),
        )
    )
    assert ledger.task(source.task_id).holder_session_id == successor.session_id
    assert (
        ledger.task(source.task_id).current_checkpoint_id
        == selection.selected_checkpoint.checkpoint_id
    )
    refreshed = ResumeService(ledger).select(source.task_id)
    assert late in refreshed.post_handoff_activity
    packet = PacketBuilder(ledger).build(refreshed, world.destination)
    assert all(row.action.target != "late.py" for row in packet.actions)
    assert late in packet.selection.post_handoff_activity


def test_a_checkpoint_13_after_selection_12_requires_explicit_new_selection(
    ledger: LedgerStore,
) -> None:
    world = make_world(ledger)
    source = world.selection.source_session
    for _ in range(11):
        ledger.commit_checkpoint(replace(world.selection.selected_checkpoint, checkpoint_id=""))
    selected12 = ResumeService(ledger).select(source.task_id)
    assert selected12.selected_checkpoint.seq == 12
    tip13 = ledger.commit_checkpoint(replace(world.selection.selected_checkpoint, checkpoint_id=""))
    successor = ledger.open_session(
        source.task_id, "codex", "0.162", None, source.worktree_id, None, None
    )
    result = ResumeService(ledger).take_over(selected12, successor.session_id)
    assert not result.result.ok and result.result.reason == "tip_advanced"
    assert ledger.task(source.task_id).current_checkpoint_id == tip13.checkpoint_id
    assert not ledger.handoffs(source.task_id)
    assert (
        ResumeService(ledger)
        .take_over(ResumeService(ledger).select(source.task_id), successor.session_id)
        .result.ok
    )


def test_a_two_offline_machines_resume_independent_imported_lineages(tmp_path: Path) -> None:
    with SqliteLedgerStore(tmp_path / "source") as source:
        world = make_world(source)
        original = source.task(world.selection.task_id)
        raw = export_task(source, original.task_id, CapturePolicy())
        imported_ids = []
        for name in ("machine-b", "machine-c"):
            with SqliteLedgerStore(tmp_path / name) as remote:
                repo = remote.register_repo("/offline/repo/.git", name)
                wt = remote.register_worktree(repo.repo_id, "/offline/repo", False)
                tid = import_task(remote, raw, repo.repo_id, wt.worktree_id, CapturePolicy())
                session = remote.open_session(
                    tid, "codex", "0.162", name, wt.worktree_id, None, None
                )
                assert (
                    ResumeService(remote)
                    .take_over(ResumeService(remote).select(tid), session.session_id)
                    .result.ok
                )
                assert remote.task(tid).parent_task_id is not None
                imported_ids.append(tid)
        assert len(set(imported_ids)) == 2
        assert source.task(original.task_id) == original
        assert not source.handoffs(original.task_id)
