"""v5 §11 · A · Branch rename, moved worktree, staged/untracked-only edits (capture side).

Required observation: stable identity and distinct state categories; omissions remain
visible. (Rendering of source/destination omissions is P2.)
"""

from __future__ import annotations

from pathlib import Path

import pytest

from parallax.capture import identity
from parallax.capture.ingest import ingest_hook
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import Area, EntryStatus
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.gitrepo import GitRepo


@pytest.fixture
def linked(
    git_repo: GitRepo, parallax_home: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[GitRepo, Path, str]:
    monkeypatch.setenv("PARALLAX_CLAUDE_CODE_VERSION", "2.1.247")
    wt_path = git_repo.path.parent / "feature-wt"
    git_repo.git("worktree", "add", "-q", "-b", "feature", str(wt_path))
    with SqliteLedgerStore() as store:
        reg = identity.register(wt_path, store)
        task, _ = store.start_task(reg.repo.repo_id, "Refactor config loading")
        identity.select_task(wt_path, store, task.task_id)
    return git_repo, wt_path, task.task_id


def _hook(cwd: Path, hook: str, **extra: object) -> None:
    payload = {"session_id": "s-1", "cwd": str(cwd), "permission_mode": "default", **extra}
    result = ingest_hook(
        hook, payload, policy=CapturePolicy(), background=False, scan_budget_ms=10_000
    )
    assert result.status == "captured", result


def test_identity_survives_move_and_rename(linked: tuple[GitRepo, Path, str]) -> None:
    repo, wt_path, task_id = linked
    _hook(wt_path, "SessionStart")
    moved = repo.path.parent / "moved-wt"
    repo.git("worktree", "move", str(wt_path), str(moved))
    repo.git("branch", "-m", "feature", "feature-renamed")
    _hook(moved, "Stop")
    with SqliteLedgerStore() as store:
        [session] = store.sessions(task_id)  # same session, same worktree identity
        assert session.observed_branch == "feature"  # observation at session start
        worktree = store.worktree(session.worktree_id)
        assert worktree.last_seen_path == str(moved.resolve())
        reg = identity.resolve(moved, store)
        assert reg is not None and reg.branch == "feature-renamed"
        assert reg.worktree.worktree_id == session.worktree_id


def test_staged_only_and_untracked_only_edits_stay_distinct(
    linked: tuple[GitRepo, Path, str],
) -> None:
    _repo, wt_path, task_id = linked
    wt = GitRepo(wt_path)
    wt.write("staged_only.py", "x = 1\n")
    wt.git("add", "staged_only.py")
    wt.write("untracked_only.py", "y = 2\n")
    wt.write(".env.local", "TOKEN=1\n")  # an omission that must stay visible
    _hook(wt_path, "Stop")
    with SqliteLedgerStore() as store:
        [session] = store.sessions(task_id)
        [cp] = store.checkpoints(session.session_id)
        assert cp.observation_id is not None
        obs = store.observation(cp.observation_id)
    by_key = {(e.path, e.area): e for e in obs.entries}
    assert by_key[("staged_only.py", Area.STAGED)].status is EntryStatus.INCLUDED
    assert ("staged_only.py", Area.UNSTAGED) not in by_key
    assert by_key[("untracked_only.py", Area.UNTRACKED)].status is EntryStatus.INCLUDED
    hidden = [e for e in obs.entries if e.status is EntryStatus.EXCLUDED]
    assert len(hidden) == 1 and hidden[0].path is None and hidden[0].path_token
