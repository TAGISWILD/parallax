"""Read the coding apps' own local session logs (roadmap v6 step 2, PROPOSED).

Each app already writes its conversation to disk. These readers turn the part of a
log that belongs to a Parallax session into normalised entries: the person's
messages, the agent's visible text, its thinking (Claude Code) or reasoning summaries
(Codex; the raw reasoning is encrypted by the provider and never read), tool calls
and truncated tool results.

Formats are undocumented and change between versions; unknown records are skipped,
never guessed. Only the file linked to one Parallax session is read.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

Kind = Literal["user", "assistant", "thinking", "reasoning_summary", "tool_call", "tool_result"]
Format = Literal["claude_code", "codex"]

MAX_TEXT = 4_000
MAX_TOOL_TEXT = 1_200
SEARCH_DAYS = 7
SEARCH_FILES = 300

# Codex injects these as "user" messages; they are setup, not the person's request.
_CODEX_INJECTED = (
    "<environment_context>",
    "<user_instructions>",
    "# AGENTS.md instructions",
    "<permissions",
    "<turn_aborted>",
)


@dataclass(frozen=True, slots=True)
class Entry:
    line: int  # 0-based line in the source file
    part: int  # block index within the line
    at: str | None
    kind: Kind
    text: str
    tool: str | None = None
    truncated: bool = False


def _cap(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + f" …[{len(text) - limit} more characters]", True


def _entry(
    line: int, part: int, at: str | None, kind: Kind, text: str, tool: str | None = None
) -> Entry | None:
    text = text.strip()
    if not text:
        return None
    capped, cut = _cap(text, MAX_TOOL_TEXT if kind in ("tool_call", "tool_result") else MAX_TEXT)
    return Entry(line, part, at, kind, capped, tool, cut)


def _lines(path: Path | bytes, start: int) -> Iterator[tuple[int, dict[str, Any]]]:
    source = (
        io.StringIO(path.decode("utf-8", errors="replace"), newline=None)
        if isinstance(path, bytes)
        else path.open(encoding="utf-8", errors="replace")
    )
    with source as stream:
        for number, raw in enumerate(stream):
            if number < start:
                continue
            if not raw.endswith("\n"):
                return  # a line still being written: read it next time
            try:
                record = json.loads(raw)
            except ValueError:
                continue
            if isinstance(record, dict):
                yield number, record


def _flatten(content: object) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return ""


def _compact(value: object) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    except (TypeError, ValueError):
        return ""


# ------------------------------------------------------------------ Claude Code


def read_claude_code(path: Path | bytes, start: int = 0) -> tuple[list[Entry], int]:
    """Entries from ``start``; returns (entries, next line to read)."""
    out: list[Entry] = []
    next_line = start
    names: dict[str, str] = {}
    for number, record in _lines(path, start):
        next_line = number + 1
        kind = record.get("type")
        if kind not in ("user", "assistant") or record.get("isSidechain"):
            continue
        at = record.get("timestamp") if isinstance(record.get("timestamp"), str) else None
        message = record.get("message")
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if kind == "user" and isinstance(content, str):
            e = _entry(number, 0, at, "user", content)
            if e:
                out.append(e)
            continue
        if not isinstance(content, list):
            continue
        for part, block in enumerate(content):
            if not isinstance(block, dict):
                continue
            btype = block.get("type")
            e = None
            if btype == "thinking":
                e = _entry(number, part, at, "thinking", str(block.get("thinking") or ""))
            elif btype == "text":
                e = _entry(
                    number,
                    part,
                    at,
                    "assistant" if kind == "assistant" else "user",
                    str(block.get("text") or ""),
                )
            elif btype == "tool_use":
                name = str(block.get("name") or "tool")
                names[str(block.get("id"))] = name
                e = _entry(number, part, at, "tool_call", _compact(block.get("input")), name)
            elif btype == "tool_result":
                name = names.get(str(block.get("tool_use_id")), "tool")
                e = _entry(number, part, at, "tool_result", _flatten(block.get("content")), name)
            if e:
                out.append(e)
    return out, next_line


# ------------------------------------------------------------------------ Codex


def read_codex(path: Path | bytes, start: int = 0) -> tuple[list[Entry], int]:
    out: list[Entry] = []
    next_line = start
    names: dict[str, str] = {}
    for number, record in _lines(path, start):
        next_line = number + 1
        if record.get("type") != "response_item":
            continue
        payload = record.get("payload")
        if not isinstance(payload, dict):
            continue
        at = record.get("timestamp") if isinstance(record.get("timestamp"), str) else None
        ptype = payload.get("type")
        e = None
        if ptype == "message":
            role = payload.get("role")
            text = _flatten(payload.get("content"))
            if role == "user" and not text.lstrip().startswith(_CODEX_INJECTED):
                e = _entry(number, 0, at, "user", text)
            elif role == "assistant":
                e = _entry(number, 0, at, "assistant", text)
        elif ptype == "reasoning":
            summary = payload.get("summary")
            e = _entry(number, 0, at, "reasoning_summary", _flatten(summary))
        elif ptype in ("function_call", "custom_tool_call"):
            name = str(payload.get("name") or "tool")
            names[str(payload.get("call_id"))] = name
            args = payload.get("arguments", payload.get("input"))
            e = _entry(number, 0, at, "tool_call", _compact(args), name)
        elif ptype in ("function_call_output", "custom_tool_call_output"):
            name = names.get(str(payload.get("call_id")), "tool")
            output = payload.get("output")
            e = _entry(number, 0, at, "tool_result", _flatten(output) or _compact(output), name)
        if e:
            out.append(e)
    return out, next_line


READERS = {"claude_code": read_claude_code, "codex": read_codex}


# --------------------------------------------------------------------- locating


def _recent(pattern_root: Path, glob: str) -> list[Path]:
    if not pattern_root.is_dir():
        return []
    cutoff = time.time() - SEARCH_DAYS * 86_400
    files = []
    for path in pattern_root.glob(glob):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        if mtime >= cutoff:
            files.append((mtime, path))
    return [p for _m, p in sorted(files, reverse=True)[:SEARCH_FILES]]


def _contains(path: Path, needle: bytes) -> bool:
    try:
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                if needle in chunk:
                    return True
    except OSError:
        return False
    return False


def locate(
    home: Path, adapter: str, session_ref: str | None, parallax_session_id: str
) -> tuple[Path, Format] | None:
    """The app log for one Parallax session, or ``None``.

    Claude Code names its log after the session ID it also gives the server. For any
    app, the log that contains this Parallax session's ID (every Parallax result
    carries it) is the right one."""
    claude_root = home / ".claude" / "projects"
    codex_root = home / ".codex" / "sessions"
    if adapter == "claude_code" and session_ref and "/" not in session_ref:
        for path in claude_root.glob(f"*/{session_ref}.jsonl"):
            return path, "claude_code"
    needle = parallax_session_id.encode()
    order: list[tuple[Path, str, Format]] = [
        (codex_root, "**/rollout-*.jsonl", "codex"),
        (claude_root, "*/*.jsonl", "claude_code"),
    ]
    if adapter == "claude_code":
        order.reverse()
    for root, pattern, fmt in order:
        for path in _recent(root, pattern):
            if _contains(path, needle):
                return path, fmt
    return None


def home_dir(environ: dict[str, str] | os._Environ[str] | None = None) -> Path:
    env = environ if environ is not None else os.environ
    return Path(env.get("HOME") or Path.home())
