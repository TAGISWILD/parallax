from __future__ import annotations

import multiprocessing as mp
from pathlib import Path
from typing import Any

import pytest

from parallax.contracts.records import Checkpoint, Coverage
from parallax.handoff.resume import ResumeService
from parallax.store.sqlite import SqliteLedgerStore


def _race(root: str, task_id: str, session_id: str, barrier: Any, queue: Any) -> None:
    with SqliteLedgerStore(Path(root), fs_type=lambda _: "local") as store:
        service = ResumeService(store)
        selection = service.select(task_id)
        barrier.wait(timeout=20)
        queue.put(service.take_over(selection, session_id).result.reason)


def test_resume_competing_processes_commit_exactly_one_handoff(tmp_path: Path) -> None:
    root = tmp_path / "ledger"
    with SqliteLedgerStore(root, fs_type=lambda _: "local") as store:
        repo = store.register_repo("/demo/.git", "demo")
        wt = store.register_worktree(repo.repo_id, "/demo", False)
        task, _ = store.start_task(repo.repo_id, "race")
        sessions = [
            store.open_session(task.task_id, "fixture", "1", ref, wt.worktree_id, None, None)
            for ref in ("a", "b", "c")
        ]
        cp = store.commit_checkpoint(
            Checkpoint(
                "", sessions[0].session_id, 0, None, None, 1, None, (), Coverage.UNKNOWN, None, ""
            )
        )
    ctx = mp.get_context("spawn")
    barrier = ctx.Barrier(2)
    queue = ctx.Queue()
    processes = [
        ctx.Process(target=_race, args=(str(root), task.task_id, s.session_id, barrier, queue))
        for s in sessions[1:]
    ]
    try:
        for process in processes:
            process.start()
        results = [queue.get(timeout=30) for _ in processes]
        for process in processes:
            process.join(timeout=20)
            assert process.exitcode == 0
        assert sorted(results) == ["generation_changed", "ok"]
        with SqliteLedgerStore(root, fs_type=lambda _: "local") as store:
            assert len(store.handoffs(task.task_id)) == 1
            assert store.task(task.task_id).holder_generation == 1
            assert store.task(task.task_id).current_checkpoint_id == cp.checkpoint_id
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
        queue.close()
        queue.join_thread()


def _advance(root: str, session_id: str) -> None:
    with SqliteLedgerStore(Path(root), fs_type=lambda _: "local") as store:
        store.commit_checkpoint(
            Checkpoint("", session_id, 0, None, None, 1, None, (), Coverage.UNKNOWN, None, "")
        )


@pytest.mark.parametrize("different_holder", [False, True])
def test_cross_process_checkpoint_advance_invalidates_original_selection(
    tmp_path: Path, different_holder: bool
) -> None:
    root = tmp_path / "ledger"
    with SqliteLedgerStore(root, fs_type=lambda _: "local") as store:
        repo = store.register_repo("/demo/.git", "demo")
        wt = store.register_worktree(repo.repo_id, "/demo", False)
        task, _ = store.start_task(repo.repo_id, "race")
        sessions = [
            store.open_session(task.task_id, "fixture", "1", ref, wt.worktree_id, None, None)
            for ref in ("a", "b", "c")
        ]
        first = store.commit_checkpoint(
            Checkpoint(
                "", sessions[0].session_id, 0, None, None, 1, None, (), Coverage.UNKNOWN, None, ""
            )
        )
        service = ResumeService(store)
        if different_holder:
            assert service.take_over(service.select(task.task_id), sessions[1].session_id).result.ok
        selected = service.select(task.task_id, first.checkpoint_id)
        holder = sessions[1] if different_holder else sessions[0]
        process = mp.get_context("spawn").Process(
            target=_advance, args=(str(root), holder.session_id)
        )
        process.start()
        process.join(timeout=20)
        try:
            assert process.exitcode == 0
            before = store.task(task.task_id)
            result = service.take_over(selected, sessions[2].session_id)
            assert result.result.reason == (
                "current_checkpoint_changed" if different_holder else "tip_advanced"
            )
            assert store.task(task.task_id) == before
            assert len(store.handoffs(task.task_id)) == int(different_holder)
        finally:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)
