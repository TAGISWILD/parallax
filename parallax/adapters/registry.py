"""Adapter registry and detection (P1 S06/S07)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from parallax.adapters.base import BaseAdapter, parse_version, record_version
from parallax.adapters.claude_code import ClaudeCodeAdapter
from parallax.adapters.codex import CodexAdapter

ADAPTERS: dict[str, type[BaseAdapter]] = {
    "claude_code": ClaudeCodeAdapter,
    "codex": CodexAdapter,
}

_EXECUTABLES = {"claude_code": "claude", "codex": "codex"}

# Hook events each adapter needs installed, for the PRISM integration (P1 S06/S08
# follow-up in the prism repo): event -> matcher (None = all).
REQUIRED_HOOKS: dict[str, dict[str, str | None]] = {
    "claude_code": {
        "SessionStart": "startup|resume|clear|compact",
        "UserPromptSubmit": None,
        "PostToolUse": None,
        "PostToolUseFailure": None,
        "Stop": None,
        "StopFailure": None,
        "PreCompact": None,
        "SessionEnd": None,
    },
    "codex": {
        "SessionStart": "startup|resume|clear",
        "UserPromptSubmit": None,
        "PostToolUse": None,
        "Stop": None,
    },
}


def get(name: str, store_root: Path | None = None) -> BaseAdapter:
    try:
        return ADAPTERS[name](store_root)
    except KeyError:
        raise KeyError(f"unknown adapter {name!r}") from None


def detect(payload: Mapping[str, Any]) -> str | None:
    """Which adapter sent ``payload``, from its shape (mirrors PRISM's ``host_of``).

    Returns ``None`` rather than guessing.
    """
    host = payload.get("host")
    if host in ("claude-code", "claude_code"):
        return "claude_code"
    if host == "codex":
        return "codex"
    transcript = payload.get("transcript_path") or payload.get("transcriptPath")
    if isinstance(transcript, str):
        normalised = transcript.replace("\\", "/").lower()
        if "/.claude/" in normalised:
            return "claude_code"
        if "/.codex/" in normalised:
            return "codex"
    if "permission_mode" in payload:
        return "claude_code"
    if "turn_id" in payload:
        return "codex"
    return None


def detect_installed(name: str, store_root: Path, timeout: float = 5.0) -> str | None:
    """Run ``<agent> --version`` (CLI only, never in a hook) and cache the result."""
    executable = shutil.which(_EXECUTABLES[name])
    if executable is None:
        return None
    try:
        out = subprocess.run(
            [executable, "--version"], capture_output=True, text=True, timeout=timeout, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    version = parse_version(out)
    if version is not None:
        record_version(store_root, name, version)
    return version
