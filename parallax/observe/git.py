"""Small, bounded git plumbing helpers shared by identity and observation."""

from __future__ import annotations

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

GIT_TIMEOUT_S = 5.0

# Never let a user's git config run pagers, fsmonitor hooks or credential prompts.
_GIT_ENV_OVERRIDES = {
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_OPTIONAL_LOCKS": "0",  # observation must not take index.lock
    "LC_ALL": "C",
}


class GitError(RuntimeError):
    pass


def run_git(cwd: Path, *args: str, timeout: float = GIT_TIMEOUT_S) -> bytes:
    env = {**os.environ, **_GIT_ENV_OVERRIDES}
    try:
        proc = subprocess.run(
            ["git", "-c", "core.fsmonitor=false", "-c", "core.quotePath=false", *args],
            cwd=cwd,
            capture_output=True,
            timeout=timeout,
            env=env,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise GitError(f"git {args[0]} failed: {exc}") from exc
    if proc.returncode != 0:
        message = proc.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"git {args[0]} failed: {message}")
    return proc.stdout


@dataclass(frozen=True, slots=True)
class GitDirs:
    toplevel: Path  # working tree root
    git_dir: Path  # per-worktree git dir (".git" or ".git/worktrees/<name>")
    common_dir: Path  # shared by all linked worktrees of one repository


def git_dirs(path: Path) -> GitDirs:
    out = run_git(
        path,
        "rev-parse",
        "--path-format=absolute",
        "--show-toplevel",
        "--git-dir",
        "--git-common-dir",
    )
    lines = out.decode("utf-8").splitlines()
    if len(lines) != 3:
        raise GitError(f"unexpected rev-parse output for {path}")
    top, git_dir, common = (Path(line).resolve() for line in lines)
    return GitDirs(top, git_dir, common)


def _resolve_ref(common_dir: Path, git_dir: Path, ref: str) -> str | None:
    for base in (git_dir, common_dir):
        candidate = base / ref
        if candidate.is_file():
            value = candidate.read_text(encoding="utf-8").strip()
            return value or None
    packed = common_dir / "packed-refs"
    if packed.is_file():
        for line in packed.read_text(encoding="utf-8").splitlines():
            if line and not line.startswith(("#", "^")):
                sha, _, name = line.partition(" ")
                if name == ref:
                    return sha
    return None


def head_state(dirs: GitDirs) -> tuple[str | None, str | None]:
    """(branch, HEAD sha) read from files, without spawning git (fast enough for hooks).

    Detached HEAD gives ``(None, sha)``; an unborn branch gives ``(branch, None)``.
    """
    try:
        head = (dirs.git_dir / "HEAD").read_text(encoding="utf-8").strip()
    except OSError:
        return None, None
    if head.startswith("ref: "):
        ref = head[5:].strip()
        branch = ref.removeprefix("refs/heads/") if ref.startswith("refs/heads/") else None
        try:
            return branch, _resolve_ref(dirs.common_dir, dirs.git_dir, ref)
        except OSError:
            return branch, None
    return None, head or None
