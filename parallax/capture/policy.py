"""Capture policy and normalisation (P1 S05; v5 §4 and §5; decision D3).

* Fields: only the allowlist survives. Configuration can narrow it, never widen it
  (widening needs a policy decision).
* Commands: never stored. ``program`` is the first real token (environment
  assignments skipped, so ``TOKEN=abc pytest`` cannot leak ``abc``),
  ``command_digest`` is SHA-256 of the full command, and ``test_scope`` lists only the
  path-like arguments of a recognised test runner.
* Paths: made root-relative. Exclusion globs apply before persistence (and again
  before egress, by the egress owner). Excluded paths become an opaque, store-keyed
  ``path_token`` when ``hide_excluded_paths`` is on. Matching follows the actual
  filesystem's case sensitivity, probed once per worktree; paths are never lowercased
  globally.
"""

from __future__ import annotations

import contextlib
import functools
import hashlib
import hmac
import os
import re
import secrets
import shlex
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from parallax.contracts.digest import sha256_hex
from parallax.contracts.policy import DEFAULT_ALLOWED_FIELDS, DEFAULT_EXCLUDE_GLOBS, CapturePolicy
from parallax.contracts.records import FieldValue
from parallax.flags import tool_prism_settings

TOKEN_KEY_FILE = "path-token.key"

# ------------------------------------------------------------------ configuration


def load_policy(cwd: Path | None = None) -> CapturePolicy:
    """Build the capture policy from ``[tool.prism]`` settings (D3 defaults otherwise).

    Keys: ``parallax_exclude`` (extra globs, added to the defaults), ``parallax_capture_fields``
    (narrows the allowlist), ``parallax_hide_excluded_paths``, ``parallax_store_request_text``,
    ``parallax_max_entry_bytes``, ``parallax_scan_budget_ms``.
    """
    settings = tool_prism_settings(cwd)
    extra = settings.get("parallax_exclude", [])
    if not isinstance(extra, list) or not all(isinstance(g, str) for g in extra):
        raise ValueError("parallax_exclude must be a list of glob strings")
    fields = settings.get("parallax_capture_fields")
    allowed = DEFAULT_ALLOWED_FIELDS
    if fields is not None:
        if not isinstance(fields, list):
            raise ValueError("parallax_capture_fields must be a list")
        allowed = DEFAULT_ALLOWED_FIELDS & frozenset(str(f) for f in fields)

    def flag(key: str, default: bool) -> bool:
        value = settings.get(key, default)
        if not isinstance(value, bool):
            raise ValueError(f"{key} must be true or false")
        return value

    def number(key: str, default: int) -> int:
        value = settings.get(key, default)
        if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
            raise ValueError(f"{key} must be a positive integer")
        return value

    base = CapturePolicy()
    return CapturePolicy(
        allowed_fields=allowed,
        exclude_globs=(*DEFAULT_EXCLUDE_GLOBS, *extra),
        hide_excluded_paths=flag("parallax_hide_excluded_paths", base.hide_excluded_paths),
        store_request_text=flag("parallax_store_request_text", base.store_request_text),
        max_entry_bytes=number("parallax_max_entry_bytes", base.max_entry_bytes),
        scan_budget_ms=number("parallax_scan_budget_ms", base.scan_budget_ms),
    )


def load_token_key(store_root: Path) -> bytes:
    """Per-store secret that keys path tokens, so tokens cannot be guessed offline."""
    path = store_root / TOKEN_KEY_FILE
    try:
        key = path.read_bytes()
        if len(key) >= 32:
            return key
    except FileNotFoundError:
        pass
    key = secrets.token_bytes(32)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        return path.read_bytes()  # another process won the race
    with os.fdopen(fd, "wb") as fh:
        fh.write(key)
    return key


# ------------------------------------------------------------------------ globs


@functools.lru_cache(maxsize=256)
def _glob_regex(pattern: str, case_sensitive: bool) -> re.Pattern[str]:
    out = []
    i = 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out.append("(?:.*/)?")
            i += 3
        elif pattern.startswith("/**", i) and i + 3 == len(pattern):
            out.append("(?:/.*)?")
            i += 3
        elif pattern.startswith("**", i):
            out.append(".*")
            i += 2
        elif pattern[i] == "*":
            out.append("[^/]*")
            i += 1
        elif pattern[i] == "?":
            out.append("[^/]")
            i += 1
        else:
            out.append(re.escape(pattern[i]))
            i += 1
    return re.compile("".join(out) + r"\Z", 0 if case_sensitive else re.IGNORECASE)


def glob_match(rel: str, pattern: str, *, case_sensitive: bool = True) -> bool:
    """gitignore-style match: a pattern without ``/`` matches the basename at any depth."""
    if "/" not in pattern.rstrip("/"):
        name = rel.rsplit("/", 1)[-1]
        return bool(_glob_regex(pattern, case_sensitive).match(name))
    return bool(_glob_regex(pattern.lstrip("/"), case_sensitive).match(rel))


# -------------------------------------------------------------------- filesystem


_case_cache: dict[str, bool] = {}


def probe_case_sensitive(directory: Path) -> bool:
    """Whether the filesystem holding ``directory`` distinguishes case. Read-only probe.

    Looks for a sibling spelled with swapped case that is the same file. Cached per
    directory. Falls back to the platform default when the name has no letters.
    """
    key = str(directory)
    if key in _case_cache:
        return _case_cache[key]
    result = sys.platform not in ("win32", "darwin")
    name = directory.name
    swapped = name.swapcase()
    if swapped != name:
        twin = directory.with_name(swapped)
        with contextlib.suppress(OSError):
            result = not (twin.exists() and os.path.samefile(twin, directory))
    _case_cache[key] = result
    return result


@dataclass(frozen=True, slots=True)
class PathPolicy:
    """Path handling for one worktree."""

    root: Path
    policy: CapturePolicy
    case_sensitive: bool
    token_key: bytes

    def relativise(self, raw: str) -> str | None:
        """Root-relative POSIX path, or ``None`` when ``raw`` is outside the root."""
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = self.root / candidate
        root = os.path.normpath(str(self.root))
        full = os.path.normpath(str(candidate))
        cmp_root, cmp_full = (root, full) if self.case_sensitive else (root.lower(), full.lower())
        if cmp_full == cmp_root:
            return "."
        prefix = cmp_root.rstrip(os.sep) + os.sep
        if not cmp_full.startswith(prefix):
            return None
        return PurePosixPath(*Path(full[len(prefix) :]).parts).as_posix()

    def is_excluded(self, rel: str) -> bool:
        return any(
            glob_match(rel, g, case_sensitive=self.case_sensitive)
            for g in self.policy.exclude_globs
        )

    def token(self, rel: str) -> str:
        key_text = rel if self.case_sensitive else rel.lower()
        mac = hmac.new(self.token_key, key_text.encode("utf-8"), hashlib.sha256).hexdigest()
        return "tok:" + mac[:24]

    def present(self, raw: str) -> tuple[str | None, str | None, bool]:
        """(path, path_token, excluded) for storage. Outside-root paths are tokenised."""
        rel = self.relativise(raw)
        if rel is None:
            return None, self.token(raw), True
        if self.is_excluded(rel):
            if self.policy.hide_excluded_paths:
                return None, self.token(rel), True
            return rel, None, True
        return rel, None, False


# ---------------------------------------------------------------------- commands

_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_CONTROL = frozenset({"&&", "||", ";", "|", "&"})
_DIRECT_RUNNERS = frozenset(
    {
        "pytest",
        "py.test",
        "tox",
        "nox",
        "jest",
        "vitest",
        "mocha",
        "ava",
        "rspec",
        "phpunit",
        "ctest",
        "unittest",
    }
)
_SUBCOMMAND_RUNNERS: dict[str, set[str]] = {
    "go": {"test"},
    "cargo": {"test", "nextest"},
    "dotnet": {"test"},
    "mvn": {"test", "verify"},
    "gradle": {"test", "check"},
    "gradlew": {"test", "check"},
    "make": {"test", "check"},
    "npm": {"test", "t"},
    "pnpm": {"test", "t"},
    "yarn": {"test"},
    "bun": {"test"},
}
_LAUNCHERS: dict[str, set[str]] = {
    "uv": {"run"},
    "poetry": {"run"},
    "pipenv": {"run"},
    "npx": set(),
    "pnpx": set(),
}
_PYTHONS = re.compile(r"^(python[0-9.]*|py|pypy[0-9.]*)$")


@dataclass(frozen=True, slots=True)
class CommandSummary:
    program: str
    command_digest: str
    test_scope: tuple[str, ...] | None  # None: not a recognised test run; () whole suite


def _program_name(token: str) -> str:
    name = re.split(r"[\\/]", token)[-1].lower()
    for suffix in (".exe", ".cmd", ".bat"):
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def _tokens(command: str | Sequence[str]) -> list[str]:
    if not isinstance(command, str):
        return [str(t) for t in command]
    posix = "\\" not in command  # Windows paths: POSIX rules would eat the backslashes
    try:
        tokens = shlex.split(command, posix=posix)
    except ValueError:
        tokens = command.split()
    if not posix:
        tokens = [t[1:-1] if len(t) >= 2 and t[0] == t[-1] and t[0] in "'\"" else t for t in tokens]
    return tokens


def _segments(tokens: list[str]) -> list[list[str]]:
    segments: list[list[str]] = [[]]
    for token in tokens:
        if token in _CONTROL:
            segments.append([])
        else:
            segments[-1].append(token)
    return [s for s in segments if s]


def _strip_assignments(tokens: list[str]) -> list[str]:
    i = 0
    while i < len(tokens) and _ASSIGNMENT.match(tokens[i]):
        i += 1
    if i < len(tokens) and _program_name(tokens[i]) == "env":
        i += 1
        while i < len(tokens) and (_ASSIGNMENT.match(tokens[i]) or tokens[i].startswith("-")):
            i += 1
    return tokens[i:]


def _looks_like_path(arg: str) -> bool:
    if arg.startswith("-") or "=" in arg or "://" in arg:
        return False
    return "/" in arg or "\\" in arg or bool(re.search(r"\.[A-Za-z0-9]{1,5}$", arg))


def _test_args(tokens: list[str]) -> list[str] | None:
    """Arguments after a recognised test runner, or ``None`` if this is not a test run."""
    if not tokens:
        return None
    name = _program_name(tokens[0])
    rest = tokens[1:]
    if name in _LAUNCHERS:
        subs = _LAUNCHERS[name]
        if subs:
            if not rest or rest[0] not in subs:
                return None
            rest = rest[1:]
        return _test_args(rest)
    if name in _DIRECT_RUNNERS:
        return rest
    if _PYTHONS.match(name):
        while rest and rest[0].startswith("-") and rest[0] != "-m":
            rest = rest[2:] if rest[0] in ("-X", "-W", "-Q") else rest[1:]
        if len(rest) >= 2 and rest[0] == "-m" and rest[1] in ("pytest", "unittest", "tox", "nox"):
            return rest[2:]
        return None
    if name in _SUBCOMMAND_RUNNERS:
        positional = [t for t in rest if not t.startswith("-")]
        if positional and positional[0] in _SUBCOMMAND_RUNNERS[name]:
            return rest[rest.index(positional[0]) + 1 :]
        if (
            name in ("npm", "pnpm", "yarn")
            and len(positional) >= 2
            and positional[0] == "run"
            and positional[1].startswith("test")
        ):
            return []
        return None
    return None


_SHELLS = frozenset({"bash", "sh", "zsh", "dash", "fish", "pwsh", "powershell", "cmd"})
_SHELL_RUN_FLAGS = frozenset({"-c", "-lc", "-ic", "-ilc", "/c", "/C", "-Command", "-command"})


def _unwrap_shell(tokens: list[str]) -> list[str]:
    """``bash -lc "pytest x"`` (how Codex runs every command) becomes ``pytest x``."""
    for _ in range(3):  # bounded: nested wrappers are rare
        core = _strip_assignments(tokens)
        if len(core) >= 3 and _program_name(core[0]) in _SHELLS and core[1] in _SHELL_RUN_FLAGS:
            tokens = _tokens(core[2])
            continue
        break
    return tokens


def minimise_command(command: str | Sequence[str]) -> CommandSummary:
    """Never returns the command or any argument other than test path scopes."""
    full = command if isinstance(command, str) else " ".join(shlex.quote(str(t)) for t in command)
    tokens = _unwrap_shell(_tokens(command))
    segments = [_strip_assignments(s) for s in _segments(tokens)]
    segments = [s for s in segments if s]
    program = _program_name(segments[0][0]) if segments else ""
    scope: tuple[str, ...] | None = None
    for segment in segments:
        args = _test_args(segment)
        if args is not None:
            paths = [a.split("::", 1)[0] for a in args if _looks_like_path(a.split("::", 1)[0])]
            scope = tuple(dict.fromkeys(paths))
            break
    return CommandSummary(program, sha256_hex(full), scope)


# ------------------------------------------------------------------- application


def encode_scope(scope: Sequence[str]) -> str:
    """``test_scope`` field value: paths joined by newlines; ``"."`` means the whole suite."""
    return "\n".join(scope) if scope else "."


def apply_policy(fields: Mapping[str, Any], paths: PathPolicy) -> dict[str, FieldValue]:
    """Allowlist the fields and apply path exclusion. Safe to persist afterwards."""
    out: dict[str, FieldValue] = {}
    for key, value in paths.policy.allow_fields(fields).items():
        if value is not None and not isinstance(value, (str, int, bool)):
            continue  # only flat values are ever stored
        out[key] = value
    target = out.get("target_path")
    if isinstance(target, str):
        path, token, _excluded = paths.present(target)
        out["target_path"] = path if path is not None else token
    scope = out.get("test_scope")
    if isinstance(scope, str) and scope != ".":
        kept = []
        for item in scope.split("\n"):
            path, token, _excluded = paths.present(item)
            kept.append(path if path is not None else token or "")
        out["test_scope"] = "\n".join(k for k in kept if k) or "."
    return out
