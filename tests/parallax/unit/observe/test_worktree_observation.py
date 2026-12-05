"""P1 S10: worktree observation."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest

from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import Area, EntryStatus, FsStability, Worktree
from parallax.observe import worktree as wt_mod
from parallax.observe.worktree import observe_worktree
from tests.parallax.gitrepo import GitRepo

KEY = b"k" * 32
BUDGET = 10_000


def worktree_of(repo: GitRepo) -> Worktree:
    return Worktree("wt-1", "repo-1", str(repo.path), False, "2026-01-01T00:00:00.000Z")


def observe(repo: GitRepo, policy: CapturePolicy | None = None, **kw: Any) -> Any:
    return observe_worktree(
        worktree_of(repo),
        policy or CapturePolicy(),
        kw.pop("budget_ms", BUDGET),
        token_key=KEY,
        **kw,
    )


def by_path(obs: Any) -> dict[tuple[str | None, Area], Any]:
    return {(e.path, e.area): e for e in obs.entries}


def test_clean_worktree_is_stable(git_repo: GitRepo) -> None:
    obs = observe(git_repo)
    head = git_repo.git("rev-parse", "HEAD")
    assert obs.stability is FsStability.STABLE
    assert obs.entries == ()
    assert obs.head_start == obs.head_end == head
    assert obs.index_fingerprint and obs.working_fingerprint
    assert obs.omitted_count == 0


def test_areas_are_separate(git_repo: GitRepo) -> None:
    git_repo.write("src/app.py", "print('staged')\n")
    git_repo.git("add", "src/app.py")
    git_repo.write("src/app.py", "print('staged then edited')\n")
    git_repo.write("README.md", "unstaged only\n")
    git_repo.write("notes/new.txt", "untracked\n")
    git_repo.write("staged_only.py", "x = 1\n")
    git_repo.git("add", "staged_only.py")
    entries = by_path(observe(git_repo))
    assert set(entries) == {
        ("src/app.py", Area.STAGED),
        ("src/app.py", Area.UNSTAGED),
        ("README.md", Area.UNSTAGED),
        ("notes/new.txt", Area.UNTRACKED),
        ("staged_only.py", Area.STAGED),
    }
    staged = entries[("src/app.py", Area.STAGED)]
    unstaged = entries[("src/app.py", Area.UNSTAGED)]
    assert staged.digest.startswith("git:") and unstaged.digest.startswith("sha256:")
    assert all(e.status is EntryStatus.INCLUDED for e in entries.values())


def test_index_and_working_fingerprints_are_independent(git_repo: GitRepo) -> None:
    base = observe(git_repo)
    git_repo.write("README.md", "changed\n")
    working_only = observe(git_repo)
    assert working_only.index_fingerprint == base.index_fingerprint
    assert working_only.working_fingerprint != base.working_fingerprint
    git_repo.git("add", "README.md")
    staged = observe(git_repo)
    assert staged.index_fingerprint != base.index_fingerprint
    assert staged.working_fingerprint == base.working_fingerprint  # working tree == index now


def test_deleted_files(git_repo: GitRepo) -> None:
    (git_repo.path / "README.md").unlink()
    git_repo.git("rm", "-q", "--cached", "src/app.py")
    entries = by_path(observe(git_repo))
    assert entries[("README.md", Area.UNSTAGED)].status is EntryStatus.MISSING
    assert entries[("src/app.py", Area.STAGED)].status is EntryStatus.MISSING
    assert entries[("src/app.py", Area.UNTRACKED)].status is EntryStatus.INCLUDED


def test_excluded_entries_are_hidden_and_never_read(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_repo.write(".env", "SECRET=1\n")
    git_repo.write("config/prod.pem", "key\n")
    reads: list[str] = []
    real_open = open

    def spy(file: Any, *args: Any, **kwargs: Any) -> Any:
        reads.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr("builtins.open", spy)
    obs = observe(git_repo)
    assert {e.status for e in obs.entries} == {EntryStatus.EXCLUDED}
    assert all(e.path is None and e.path_token and e.digest is None for e in obs.entries)
    assert not any(".env" in r or "prod.pem" in r for r in reads)
    shown = observe(git_repo, CapturePolicy(hide_excluded_paths=False))
    assert {e.path for e in shown.entries} == {".env", "config/prod.pem"}


def test_oversized_binary_and_large(git_repo: GitRepo) -> None:
    git_repo.write("blob.bin", bytes(range(256)) * 4)
    git_repo.write("big.txt", "x" * 5000)
    entries = by_path(observe(git_repo, CapturePolicy(max_entry_bytes=2000)))
    binary = entries[("blob.bin", Area.UNTRACKED)]
    assert binary.status is EntryStatus.INCLUDED and binary.size == 1024
    big = entries[("big.txt", Area.UNTRACKED)]
    assert big.status is EntryStatus.OVERSIZED and big.size == 5000 and big.digest is None


@pytest.mark.skipif(sys.platform == "win32", reason="chmod cannot make files unreadable on Windows")
def test_unreadable_file(git_repo: GitRepo) -> None:
    if hasattr(os, "geteuid") and os.geteuid() == 0:
        pytest.skip("root can read anything")
    target = git_repo.write("locked.txt", "x")
    target.chmod(0)
    try:
        entries = by_path(observe(git_repo))
    finally:
        target.chmod(0o600)
    assert entries[("locked.txt", Area.UNTRACKED)].status is EntryStatus.UNREADABLE


def _symlink(target: str, link: Path) -> None:
    try:
        os.symlink(target, link)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are not available")


def test_symlink_escape_is_not_followed(git_repo: GitRepo, tmp_path: Path) -> None:
    outside = tmp_path / "outside-secret.txt"
    outside.write_text("do not read")
    _symlink(str(outside), git_repo.path / "escape")
    _symlink("src/app.py", git_repo.path / "inside")
    entries = by_path(observe(git_repo))
    assert entries[("escape", Area.UNTRACKED)].status is EntryStatus.UNSUPPORTED
    inside = entries[("inside", Area.UNTRACKED)]
    assert inside.status is EntryStatus.INCLUDED and inside.size == len("src/app.py")


def test_submodule_is_unsupported(git_repo: GitRepo) -> None:
    head = git_repo.git("rev-parse", "HEAD")
    git_repo.git("update-index", "--add", "--cacheinfo", f"160000,{head},vendor/lib")
    entries = by_path(observe(git_repo))
    assert entries[("vendor/lib", Area.STAGED)].status is EntryStatus.UNSUPPORTED


def test_nested_repository_is_unsupported(git_repo: GitRepo) -> None:
    nested = GitRepo(git_repo.path / "nested")
    nested.path.mkdir()
    nested.git("init", "-q")
    nested.write("a.txt", "a")
    nested.commit_all()
    entries = by_path(observe(git_repo))
    assert entries[("nested", Area.UNTRACKED)].status is EntryStatus.UNSUPPORTED


def test_head_change_during_scan_retries_then_stabilises(git_repo: GitRepo) -> None:
    def commit_once(attempt: int) -> None:
        if attempt == 1:
            git_repo.write("during.txt", "x")
            git_repo.commit_all("during scan")

    obs = observe(git_repo, on_scan=commit_once)
    assert obs.stability is FsStability.STABLE
    assert obs.head_start == obs.head_end == git_repo.git("rev-parse", "HEAD")


def _budget_runs_out_after(monkeypatch: pytest.MonkeyPatch, attempts: int) -> dict[str, int]:
    """Give the observer a controllable budget: ample until ``attempts`` complete scan
    attempts have read the index twice (start and end), exhausted from then on.

    Tests of "keeps changing until the budget runs out" must not depend on how fast the
    runner is: with a real wall-clock budget a slow runner can spend it all on the first
    git calls, before the changing entry is ever scanned.
    """
    reads = {"index": 0}
    real_index_fingerprint = wt_mod._index_fingerprint

    def index_fingerprint(*args: Any) -> str:
        reads["index"] += 1
        return real_index_fingerprint(*args)

    monkeypatch.setattr(wt_mod, "_index_fingerprint", index_fingerprint)
    monkeypatch.setattr(
        wt_mod._Clock, "remaining", lambda self: -1.0 if reads["index"] >= 2 * attempts else 10.0
    )
    return reads


def test_index_keeps_changing_gives_unstable(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts: list[int] = []

    def churn(attempt: int) -> None:
        attempts.append(attempt)
        git_repo.write("churn.txt", f"{attempt}")
        git_repo.git("add", "churn.txt")

    _budget_runs_out_after(monkeypatch, attempts=2)
    obs = observe(git_repo, on_scan=churn)
    assert attempts == [1, 2]  # retried, and the retry moved the index again
    assert obs.stability is FsStability.UNSTABLE
    assert obs.working_fingerprint is None  # never fabricate a snapshot
    assert obs.omitted_count == 0


def test_file_changing_while_read_is_unstable(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    git_repo.write("moving.txt", "a")
    real_lstat = os.lstat
    calls = {"n": 0}

    def lstat(path: Any, *a: Any, **k: Any) -> Any:
        result = real_lstat(path, *a, **k)
        if str(path).endswith("moving.txt"):
            calls["n"] += 1
            if calls["n"] % 2 == 0:  # second look differs: someone wrote meanwhile
                return os.stat_result((*tuple(result)[:6], result.st_size + 1, *tuple(result)[7:]))
        return result

    monkeypatch.setattr(os, "lstat", lstat)
    reads = _budget_runs_out_after(monkeypatch, attempts=2)
    obs = observe(git_repo)
    assert reads["index"] == 4  # both attempts scanned every entry, then gave up
    assert calls["n"] == 4  # moving.txt was read (two looks) on each attempt
    assert by_path(obs)[("moving.txt", Area.UNTRACKED)].status is EntryStatus.UNSTABLE
    assert obs.stability is FsStability.UNSTABLE
    assert obs.working_fingerprint is None
    assert obs.omitted_count == 0


def test_budget_exhausted_mid_scan_gives_partial(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    for n in range(6):
        git_repo.write(f"f{n}.txt", str(n))
    real_working = wt_mod._Observer.working
    done = {"n": 0}

    def slow(self: Any, *args: Any, **kwargs: Any) -> Any:
        done["n"] += 1
        return real_working(self, *args, **kwargs)

    monkeypatch.setattr(wt_mod._Observer, "working", slow)
    monkeypatch.setattr(wt_mod._Clock, "remaining", lambda self: -1.0 if done["n"] >= 2 else 10.0)
    obs = observe(git_repo)
    assert obs.stability is FsStability.PARTIAL
    assert len(obs.entries) == 2 and obs.omitted_count == 4
    assert obs.head_end is None and obs.working_fingerprint is None


def test_missing_worktree_is_unavailable(tmp_path: Path) -> None:
    gone = Worktree("wt", "r", str(tmp_path / "gone"), False, "t")
    obs = observe_worktree(gone, CapturePolicy(), BUDGET, token_key=KEY)
    assert obs.stability is FsStability.UNAVAILABLE and obs.entries == ()
    assert obs.head_start is None and obs.index_fingerprint is None


def test_non_git_directory_is_unavailable(tmp_path: Path) -> None:
    plain = Worktree("wt", "r", str(tmp_path), False, "t")
    assert (
        observe_worktree(plain, CapturePolicy(), BUDGET, token_key=KEY).stability
        is FsStability.UNAVAILABLE
    )


def test_case_insensitive_exclusion(git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch) -> None:
    git_repo.write("Certs/Server.PEM", "k")
    monkeypatch.setattr(wt_mod, "probe_case_sensitive", lambda _p: False)
    [entry] = observe(git_repo).entries
    assert entry.status is EntryStatus.EXCLUDED
    monkeypatch.setattr(wt_mod, "probe_case_sensitive", lambda _p: True)
    [entry] = observe(git_repo).entries
    assert entry.status is EntryStatus.INCLUDED and entry.path == "Certs/Server.PEM"


def test_paths_with_spaces_and_unicode(git_repo: GitRepo) -> None:
    git_repo.write("dir with space/naïve file.txt", "x")
    [entry] = observe(git_repo).entries
    assert entry.path == "dir with space/naïve file.txt"


def test_retry_out_of_budget_mid_scan_keeps_last_complete_scan(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI regression: a retry that runs out of budget before scanning any entry must
    report the previous complete scan as UNSTABLE, not an empty fragment."""
    for n in range(3):
        git_repo.write(f"r{n}.txt", str(n))
    state = {"scanning": 0}
    real_parse = wt_mod._parse_status

    def parse(raw: bytes) -> Any:
        state["scanning"] += 1  # the entry scan of attempt N starts right after this
        return real_parse(raw)

    def move_index(attempt: int) -> None:
        if attempt == 1:
            git_repo.write("moved.txt", "x")
            git_repo.git("add", "moved.txt")

    monkeypatch.setattr(wt_mod, "_parse_status", parse)
    monkeypatch.setattr(
        wt_mod._Clock, "remaining", lambda self: -1.0 if state["scanning"] >= 2 else 10.0
    )
    obs = observe(git_repo, on_scan=move_index)
    assert obs.stability is FsStability.UNSTABLE
    assert {"r0.txt", "r1.txt", "r2.txt"} <= {e.path for e in obs.entries}
    assert obs.omitted_count == 0  # the reported scan itself was complete
    assert obs.working_fingerprint is None
