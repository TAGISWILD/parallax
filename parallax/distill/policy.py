"""Resolve current policy from the registered source, never the worker's checkout."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

from parallax.capture.identity import IdentityError, resolve
from parallax.contracts.policy import CapturePolicy
from parallax.flags import prism_config_home
from parallax.store.sqlite import SqliteLedgerStore

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


def _exists(path: Path) -> bool:
    try:
        path.lstat()
        return True
    except FileNotFoundError:
        return False
    except OSError as exc:
        raise ValueError("source policy is unavailable") from exc


def _settings(root: Path) -> dict[str, Any]:
    paths = []
    config = prism_config_home() / "config.toml"
    if _exists(config):
        paths.append(config)
    for directory in (root, *root.parents):
        candidate = directory / "pyproject.toml"
        if _exists(candidate):
            paths.append(candidate)
            break
    settings: dict[str, Any] = {}
    for path in paths:
        try:
            with path.open("rb") as stream:
                data = tomllib.load(stream)
        except (OSError, ValueError) as exc:
            raise ValueError("source policy is unreadable or malformed") from exc
        tool = data.get("tool", {})
        if not isinstance(tool, dict) or not isinstance(tool.get("prism", {}), dict):
            raise ValueError("source tool.prism settings must be a table")
        settings.update(tool.get("prism", {}))
    return settings


def _projection_policy(settings: dict[str, Any]) -> CapturePolicy:
    # Match public flag precedence: process environment > project > user > default.
    # Both flags and exclusions derive from this snapshot, without reopening TOML.
    environ = dict(os.environ)

    def enabled(key: str, variable: str) -> bool:
        value = environ.get(variable, settings.get(key, False))
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            if value.strip().lower() in {"1", "true", "yes", "on"}:
                return True
            if value.strip().lower() in {"0", "false", "no", "off", ""}:
                return False
        raise ValueError("source distillation flag must be a boolean")

    if not enabled("parallax", "PARALLAX") or not enabled("parallax_distill", "PARALLAX_DISTILL"):
        raise ValueError("distillation is disabled for the source worktree")
    extra = settings.get("parallax_exclude", [])
    if not isinstance(extra, list) or not all(isinstance(glob, str) for glob in extra):
        raise ValueError("source parallax_exclude must be a list of glob strings")
    # Capture controls were applied by P1. P5's projection only consumes exclusions.
    return CapturePolicy(exclude_globs=(*CapturePolicy().exclude_globs, *extra))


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
    return _projection_policy(_settings(root))
