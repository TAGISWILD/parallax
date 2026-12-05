"""P1 S04: repository and worktree identity."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from parallax.capture import identity
from parallax.capture.identity import IdentityError, register, resolve, select_task, selected_task
from parallax.contracts.records import TaskState
from parallax.contracts.store import InMemoryLedgerStore, InvalidRecordError
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.gitrepo import GitRepo


@pytest.fixture
def store(tmp_path: Path) -> SqliteLedgerStore:
    return SqliteLedgerStore(tmp_path / "store")


def test_register_is_explicit_and_idempotent(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    assert resolve(git_repo.path, store) is None
    first = register(git_repo.path, store)
    again = register(git_repo.path / "src", store)
    assert again.repo == first.repo and again.worktree == first.worktree
    assert first.branch == "main" and first.head == git_repo.git("rev-parse", "HEAD")
    resolved = resolve(git_repo.path, store)
    assert resolved is not None and resolved.worktree == first.worktree


def test_identity_files_are_keyed_by_store(git_repo: GitRepo, tmp_path: Path) -> None:
    a = SqliteLedgerStore(tmp_path / "a")
    b = SqliteLedgerStore(tmp_path / "b")
    ra = register(git_repo.path, a)
    rb = register(git_repo.path, b)
    data = json.loads((ra.dirs.common_dir / identity.REPO_ID_FILE).read_text())
    assert data == {a.store_id: ra.repo.repo_id, b.store_id: rb.repo.repo_id}
    assert resolve(git_repo.path, a) is not None and resolve(git_repo.path, b) is not None


def test_linked_worktree_maps_to_same_repo(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    main = register(git_repo.path, store)
    linked_path = git_repo.path.parent / "linked"
    git_repo.git("worktree", "add", "-q", "-b", "feature", str(linked_path))
    linked = register(linked_path, store)
    assert linked.repo.repo_id == main.repo.repo_id
    assert linked.worktree.worktree_id != main.worktree.worktree_id
    assert linked.branch == "feature"


def test_moved_worktree_keeps_identity(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    old = git_repo.path.parent / "wt-old"
    new = git_repo.path.parent / "wt-new"
    git_repo.git("worktree", "add", "-q", "-b", "moving", str(old))
    before = register(old, store)
    git_repo.git("worktree", "move", str(old), str(new))
    after = resolve(new, store)
    assert after is not None
    assert after.worktree.worktree_id == before.worktree.worktree_id
    assert after.worktree.last_seen_path == str(new.resolve())


def test_renamed_branch_keeps_identity(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    before = register(git_repo.path, store)
    git_repo.git("branch", "-m", "main", "renamed")
    after = resolve(git_repo.path, store)
    assert after is not None and after.worktree.worktree_id == before.worktree.worktree_id
    assert after.branch == "renamed" and after.head == before.head


def test_separate_clone_with_same_remote_is_a_different_repo(
    git_repo: GitRepo, store: SqliteLedgerStore
) -> None:
    git_repo.git("remote", "add", "origin", "https://example.invalid/demo.git")
    clone = GitRepo(git_repo.path.parent / "clone")
    git_repo.git("clone", "-q", str(git_repo.path), str(clone.path))
    clone.git("remote", "set-url", "origin", "https://example.invalid/demo.git")
    a = register(git_repo.path, store)
    b = register(clone.path, store)
    assert a.repo.repo_id != b.repo.repo_id


def test_detached_and_unborn_head(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    head = git_repo.git("rev-parse", "HEAD")
    git_repo.git("checkout", "-q", "--detach")
    reg = register(git_repo.path, store)
    assert (reg.branch, reg.head) == (None, head)
    git_repo.git("checkout", "-q", "--orphan", "fresh")
    reg = register(git_repo.path, store)
    assert (reg.branch, reg.head) == ("fresh", None)


def test_packed_refs_are_read(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    git_repo.git("pack-refs", "--all")
    reg = register(git_repo.path, store)
    assert reg.head == git_repo.git("rev-parse", "HEAD")


def test_shared_mode_is_only_explicit(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    assert register(git_repo.path, store).worktree.shared_mode is False
    assert register(git_repo.path, store, shared_mode=True).worktree.shared_mode is True
    assert register(git_repo.path, store).worktree.shared_mode is True  # None keeps it


def test_non_git_path_is_an_identity_error(tmp_path: Path, store: SqliteLedgerStore) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(IdentityError):
        register(plain, store)
    assert resolve(plain, store) is None


def test_task_selection(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    reg = register(git_repo.path, store)
    task, _ = store.start_task(reg.repo.repo_id, "goal")
    assert selected_task(reg.dirs, store) is None
    select_task(git_repo.path, store, task.task_id)
    assert selected_task(reg.dirs, store) == task.task_id
    identity.clear_selection(git_repo.path, store)
    assert selected_task(reg.dirs, store) is None


def test_selection_rejects_closed_or_foreign_tasks(
    git_repo: GitRepo, store: SqliteLedgerStore, tmp_path: Path
) -> None:
    reg = register(git_repo.path, store)
    done, _ = store.start_task(reg.repo.repo_id, "done")
    store.set_task_state(done.task_id, TaskState.COMPLETED)
    with pytest.raises(InvalidRecordError):
        select_task(git_repo.path, store, done.task_id)
    other = GitRepo(tmp_path / "other")
    other.path.mkdir()
    other.git("init", "-q")
    foreign_reg = register(other.path, store)
    foreign, _ = store.start_task(foreign_reg.repo.repo_id, "foreign")
    with pytest.raises(InvalidRecordError):
        select_task(git_repo.path, store, foreign.task_id)


def test_selection_needs_registration(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    with pytest.raises(IdentityError, match="not registered"):
        select_task(git_repo.path, store, "0190a000-0000-7000-8000-000000000000")


def test_works_with_in_memory_store(git_repo: GitRepo) -> None:
    store = InMemoryLedgerStore()
    reg = register(git_repo.path, store)
    assert resolve(git_repo.path, store) == reg


def test_corrupt_identity_file_is_reported(git_repo: GitRepo, store: SqliteLedgerStore) -> None:
    reg = register(git_repo.path, store)
    (reg.dirs.git_dir / identity.WORKTREE_ID_FILE).write_text("not json")
    with pytest.raises(IdentityError):
        resolve(git_repo.path, store)
