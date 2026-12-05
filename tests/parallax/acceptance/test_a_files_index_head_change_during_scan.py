"""v5 §11 · A · Files/index/HEAD change during scan.

Required observation: bounded retry or unstable/partial label; no fabricated atomic
snapshot.
"""

from __future__ import annotations

from typing import Any

import pytest

from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import FsStability, Worktree
from parallax.observe import worktree as wt_mod
from parallax.observe.worktree import observe_worktree
from tests.parallax.acceptance.conftest import Capture
from tests.parallax.gitrepo import GitRepo

KEY = b"k" * 32


def _wt(repo: GitRepo) -> Worktree:
    return Worktree("wt", "r", str(repo.path), False, "t")


def test_head_moves_once_then_bounded_retry_succeeds(git_repo: GitRepo) -> None:
    def commit_during_first_scan(attempt: int) -> None:
        if attempt == 1:
            git_repo.write("x.txt", "x")
            git_repo.commit_all("concurrent commit")

    obs = observe_worktree(
        _wt(git_repo), CapturePolicy(), 10_000, token_key=KEY, on_scan=commit_during_first_scan
    )
    assert obs.stability is FsStability.STABLE
    assert obs.head_start == obs.head_end == git_repo.git("rev-parse", "HEAD")


def test_index_never_settles_is_labelled_unstable(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[int] = []

    def stage_something(attempt: int) -> None:
        attempts.append(attempt)
        git_repo.write("churn.txt", str(attempt))
        git_repo.git("add", "churn.txt")

    # Controllable budget, independent of runner speed: ample for two full attempts
    # (each reads the index fingerprint twice), exhausted after that.
    reads = {"index": 0}
    real_index_fingerprint = wt_mod._index_fingerprint

    def index_fingerprint(*args: Any) -> str:
        reads["index"] += 1
        return real_index_fingerprint(*args)

    monkeypatch.setattr(wt_mod, "_index_fingerprint", index_fingerprint)
    monkeypatch.setattr(
        wt_mod._Clock, "remaining", lambda self: -1.0 if reads["index"] >= 4 else 10.0
    )
    obs = observe_worktree(
        _wt(git_repo), CapturePolicy(), 10_000, token_key=KEY, on_scan=stage_something
    )
    assert attempts == [1, 2]  # bounded retry, and the index moved again
    assert obs.stability is FsStability.UNSTABLE
    assert obs.working_fingerprint is None


def test_budget_runs_out_mid_scan_is_partial(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(5):
        git_repo.write(f"n{n}.txt", str(n))
    seen = {"n": 0}
    real = wt_mod._Observer.working

    def counting(self: Any, *a: Any, **k: Any) -> Any:
        seen["n"] += 1
        return real(self, *a, **k)

    monkeypatch.setattr(wt_mod._Observer, "working", counting)
    monkeypatch.setattr(wt_mod._Clock, "remaining", lambda self: -1.0 if seen["n"] >= 3 else 10.0)
    obs = observe_worktree(_wt(git_repo), CapturePolicy(), 10_000, token_key=KEY)
    assert obs.stability is FsStability.PARTIAL
    assert obs.omitted_count == 2 and len(obs.entries) == 3
    assert obs.working_fingerprint is None and obs.head_end is None


def test_hook_never_attaches_a_fabricated_snapshot(capture: Capture) -> None:
    from parallax.capture.ingest import ingest_hook

    result = ingest_hook(
        "Stop", capture.payload("Stop"), policy=CapturePolicy(), background=False, scan_budget_ms=0
    )
    assert result.checkpoint_id is not None and result.observation_queued
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        [cp] = store.checkpoints(session.session_id)
        assert cp.observation_id is None  # unknown, not a guessed snapshot
