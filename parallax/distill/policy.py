"""Resolve current policy from the registered source, never the worker's checkout."""

from __future__ import annotations

import sys
from pathlib import Path

from parallax.capture.identity import IdentityError, resolve
from parallax.capture.policy import load_policy
from parallax.contracts.policy import CapturePolicy
from parallax.flags import load_flags, prism_config_home
from parallax.store.sqlite import SqliteLedgerStore

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


def source_policy(ledger: SqliteLedgerStore, session_id: str) -> CapturePolicy:
    session = ledger.session(session_id)
    worktree = ledger.worktree(session.worktree_id)
    root = Path(worktree.last_seen_path)
    try:
        registration = resolve(root, ledger, refresh=False) if root.is_dir() else None
    except IdentityError as exc:
        raise ValueError("source worktree identity is unavailable") from exc
    if (
        registration is None
        or registration.worktree.worktree_id != worktree.worktree_id
        or registration.repo.repo_id != worktree.repo_id
        or registration.dirs.toplevel.resolve() != root.resolve()
    ):
        raise ValueError("source worktree is unavailable or its identity changed")
    # The general settings loader tolerates unreadable/malformed TOML. Egress
    # cannot fall back to defaults when that could drop a source exclusion.
    paths = [prism_config_home() / "config.toml"]
    for directory in (root, *root.parents):
        candidate = directory / "pyproject.toml"
        if candidate.exists():
            paths.append(candidate)
            break
    for path in paths:
        try:
            with path.open("rb") as stream:
                tomllib.load(stream)
        except FileNotFoundError:
            if path in paths[1:]:
                raise ValueError("source policy disappeared during processing") from None
        except (OSError, ValueError) as exc:
            raise ValueError("source policy is unreadable or malformed") from exc
    if not load_flags(root).distill:
        raise ValueError("distillation is disabled for the source worktree")
    return load_policy(root)
