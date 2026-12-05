"""Repository and worktree identity (P1 S04; v5 §3).

* Registration is explicit. Paths, branches, remotes and HEAD are observations.
* Repo identity lives in ``<git-common-dir>/parallax-repo-id``; linked worktrees share
  the common dir, so they map to one repo. A separate clone has its own common dir and
  gets its own repo ID even when the remote URL matches.
* Worktree identity lives in the per-worktree git dir as ``parallax-worktree-id``.
  ``git worktree move`` and branch renames keep that directory, so identity is stable.
* The task selected for capture lives in the per-worktree git dir as ``parallax-task``.

Each identity file maps *store IDs* to record IDs (JSON), so several stores (for example
a test ``PARALLAX_HOME``) never overwrite one another's identities.
"""

from __future__ import annotations

import contextlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, runtime_checkable

from parallax.contracts import ids
from parallax.contracts.records import OPEN_TASK_STATES, RepoRegistration, Worktree
from parallax.contracts.store import InvalidRecordError, LedgerStore, NotFoundError
from parallax.observe.git import GitDirs, git_dirs, head_state
from parallax.store.lock import FileLock

REPO_ID_FILE = "parallax-repo-id"
WORKTREE_ID_FILE = "parallax-worktree-id"
SELECTED_TASK_FILE = "parallax-task"


class IdentityError(RuntimeError):
    """The path is not a git worktree, or identity files are unreadable."""


@runtime_checkable
class WorktreeRefresher(Protocol):
    def refresh_worktree(
        self, worktree_id: str, path: str, shared_mode: bool | None = None
    ) -> Worktree: ...


@dataclass(frozen=True, slots=True)
class Registration:
    repo: RepoRegistration
    worktree: Worktree
    dirs: GitDirs
    branch: str | None  # observation
    head: str | None  # observation


def _read_map(path: Path) -> dict[str, str]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        raise IdentityError(f"cannot read {path}: {exc}") from exc
    if not isinstance(data, dict):
        raise IdentityError(f"{path} is not a Parallax identity file")
    return {str(k): str(v) for k, v in data.items() if ids.is_id(str(v))}


def _write_map(path: Path, store_id: str, record_id: str) -> None:
    mapping = _read_map(path)
    mapping[store_id] = record_id
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(mapping, sort_keys=True, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _dirs(path: Path) -> GitDirs:
    try:
        return git_dirs(path)
    except Exception as exc:
        raise IdentityError(f"{path} is not inside a git worktree: {exc}") from exc


def _store_id(store: LedgerStore) -> str:
    store_id = getattr(store, "store_id", None)
    if not isinstance(store_id, str):
        raise TypeError("the store has no store_id")
    return store_id


def _known_repo(store: LedgerStore, repo_id: str | None) -> RepoRegistration | None:
    if repo_id is None:
        return None
    try:
        return store.repo(repo_id)
    except NotFoundError:
        return None


def _known_worktree(store: LedgerStore, worktree_id: str | None) -> Worktree | None:
    if worktree_id is None:
        return None
    try:
        return store.worktree(worktree_id)
    except NotFoundError:
        return None


def _refresh(store: LedgerStore, wt: Worktree, path: str, shared_mode: bool | None) -> Worktree:
    if wt.last_seen_path == path and (shared_mode is None or shared_mode == wt.shared_mode):
        return wt
    if isinstance(store, WorktreeRefresher):
        return store.refresh_worktree(wt.worktree_id, path, shared_mode)
    return wt  # the store cannot record observations of moves; identity is unaffected


def register(
    path: Path,
    store: LedgerStore,
    *,
    shared_mode: bool | None = None,
    display_name: str | None = None,
) -> Registration:
    """Explicitly register the repository and worktree containing ``path``.

    Idempotent. ``shared_mode`` is only ever set explicitly; ``None`` keeps the current
    mode (``False`` for a new worktree).
    """
    dirs = _dirs(path)
    store_id = _store_id(store)
    repo_file = dirs.common_dir / REPO_ID_FILE
    repo = _known_repo(store, _read_map(repo_file).get(store_id))
    if repo is None:
        repo = store.register_repo(str(dirs.common_dir), display_name or dirs.toplevel.name)
        _write_map(repo_file, store_id, repo.repo_id)

    wt_file = dirs.git_dir / WORKTREE_ID_FILE
    wt = _known_worktree(store, _read_map(wt_file).get(store_id))
    if wt is not None and wt.repo_id != repo.repo_id:
        wt = None  # a copied git dir: never adopt another repository's worktree
    if wt is None:
        wt = store.register_worktree(repo.repo_id, str(dirs.toplevel), bool(shared_mode))
        _write_map(wt_file, store_id, wt.worktree_id)
    else:
        wt = _refresh(store, wt, str(dirs.toplevel), shared_mode)
    branch, head = head_state(dirs)
    return Registration(repo, wt, dirs, branch, head)


def resolve(path: Path, store: LedgerStore, *, refresh: bool = True) -> Registration | None:
    """The registration for ``path``, or ``None`` when it was never registered here."""
    try:
        dirs = _dirs(path)
    except IdentityError:
        return None
    store_id = _store_id(store)
    repo = _known_repo(store, _read_map(dirs.common_dir / REPO_ID_FILE).get(store_id))
    wt = _known_worktree(store, _read_map(dirs.git_dir / WORKTREE_ID_FILE).get(store_id))
    if repo is None or wt is None or wt.repo_id != repo.repo_id:
        return None
    if refresh:
        wt = _refresh(store, wt, str(dirs.toplevel), None)
    branch, head = head_state(dirs)
    return Registration(repo, wt, dirs, branch, head)


def selection_lock(dirs: GitDirs) -> FileLock:
    """Serialize selection writers and takeover's final selection check.

    Lock order is selection file, then SQLite. Resolve/register before acquiring
    this lock; no caller may hold a database transaction while waiting for it.
    """
    return FileLock(dirs.git_dir / "parallax-task.lock", 5000, purpose="changing task selection")


def select_task(path: Path, store: LedgerStore, task_id: str) -> None:
    """Explicitly select the task that hook capture in this worktree records to (v5 §1)."""
    reg = resolve(path, store)
    if reg is None:
        raise IdentityError(f"{path} is not registered; run `parallax repo register` first")
    task = store.task(task_id)
    if task.repo_id != reg.repo.repo_id:
        raise InvalidRecordError("the task belongs to another repository")
    if task.state not in OPEN_TASK_STATES:
        raise InvalidRecordError(f"task {task_id} is {task.state.value}")
    with selection_lock(reg.dirs):
        _write_map(reg.dirs.git_dir / SELECTED_TASK_FILE, _store_id(store), task_id)


def selected_task(dirs: GitDirs, store: LedgerStore) -> str | None:
    return _read_map(dirs.git_dir / SELECTED_TASK_FILE).get(_store_id(store))


def clear_selection(path: Path, store: LedgerStore) -> None:
    dirs = _dirs(path)
    with selection_lock(dirs):
        file = dirs.git_dir / SELECTED_TASK_FILE
        mapping = _read_map(file)
        if mapping.pop(_store_id(store), None) is None:
            return
        if mapping:
            tmp = file.with_name(f"{file.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(mapping, sort_keys=True, indent=1) + "\n", encoding="utf-8")
            os.replace(tmp, file)
        else:
            with contextlib.suppress(FileNotFoundError):
                file.unlink()
