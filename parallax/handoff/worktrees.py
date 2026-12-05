"""Explicit isolated worktrees and honest shared-filesystem guidance (S06)."""

from __future__ import annotations

import os
import re

from parallax.capture import identity
from parallax.contracts.store import InvalidRecordError
from parallax.observe.git import run_git
from parallax.store.sqlite import SqliteLedgerStore

SHARED_WARNING = (
    "Shared-worktree mode: files and the index are shared; authorship may be unknown. "
    "Holder generations do not fence filesystem writes. Use separate worktrees for "
    "concurrent edits and separate test databases, ports and other external resources."
)


def shared_notice(store: SqliteLedgerStore, session_id: str) -> str | None:
    session = store.session(session_id)
    if not store.worktree(session.worktree_id).shared_mode:
        return None
    path = store.root.resolve() / f"shared-warning-{session.session_id}"
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return None
    os.close(fd)
    return SHARED_WARNING


def other_holder_in_worktree(store: SqliteLedgerStore, reg: identity.Registration) -> bool:
    return any(
        task.holder_session_id is not None
        and store.session(task.holder_session_id).worktree_id == reg.worktree.worktree_id
        for task in store.tasks(reg.repo.repo_id)
    )


def create(
    store: SqliteLedgerStore, reg: identity.Registration, name: str, ref: str
) -> identity.Registration:
    if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", name) is None:
        raise InvalidRecordError("worktree name must be a short alphanumeric slug")
    if not ref or ref.startswith("-") or any(ord(c) < 32 for c in ref):
        raise InvalidRecordError("invalid starting revision")
    commit = (
        run_git(reg.dirs.toplevel, "rev-parse", "--verify", "--end-of-options", ref + "^{commit}")
        .decode()
        .strip()
    )
    destination = reg.dirs.toplevel.parent / f"{reg.dirs.toplevel.name}-{name}"
    if destination.exists() or destination.is_symlink():
        raise InvalidRecordError("worktree destination already exists")
    hooks = store.root.resolve() / "empty-git-hooks"
    hooks.mkdir(mode=0o700, exist_ok=True)
    run_git(
        reg.dirs.toplevel,
        "-c",
        f"core.hooksPath={hooks}",
        "worktree",
        "add",
        "-b",
        name,
        str(destination),
        commit,
    )
    try:
        return identity.register(destination, store, shared_mode=False)
    except Exception as exc:
        raise InvalidRecordError(
            "Git worktree creation committed, but Parallax registration failed; "
            "run parallax repo register in the new worktree. No files were removed."
        ) from exc
