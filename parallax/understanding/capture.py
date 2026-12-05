"""Automatic capture of agents' session logs and a reasoning digest for successors.

PROPOSED (roadmap v6 step 2). Agents no longer have to write everything down: the
apps' own logs already hold the conversation, tool use and the agent's thinking
(Claude Code) or reasoning summaries (Codex). For each Parallax session, with the
person's consent, the matching log is linked once and copied incrementally into the
store. A successor gets a bounded digest (where the predecessor stopped, the latest
reasoning, the requests and recent actions) and can pull more on demand.

File reads happen outside store transactions; transactions hold SQLite work only.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from parallax.contracts import clock
from parallax.contracts.records import Session
from parallax.contracts.understanding import WITHHELD_MARK
from parallax.handoff.delivery import is_excluded
from parallax.store.sqlite import SqliteLedgerStore
from parallax.transcripts import READERS, Format, Kind, locate

REASONING_KINDS: tuple[Kind, ...] = ("thinking", "reasoning_summary")
_COLS = "session_id, line, part, at, kind, tool, text, truncated, withheld"


@dataclass(frozen=True, slots=True)
class Captured:
    session_id: str
    line: int
    part: int
    at: str | None
    kind: Kind
    tool: str | None
    text: str
    truncated: bool
    withheld: bool


@dataclass(frozen=True, slots=True)
class SyncResult:
    linked: bool
    path: str | None
    added: int
    first_line: int | None = None
    last_line: int | None = None


def _row(row: Sequence[object]) -> Captured:
    session_id, line, part, at, kind, tool, text, truncated, withheld = row
    return Captured(
        str(session_id),
        int(str(line)),
        int(str(part)),
        None if at is None else str(at),
        str(kind),  # type: ignore[arg-type]
        None if tool is None else str(tool),
        str(text),
        bool(truncated),
        bool(withheld),
    )


class TranscriptCapture:
    def __init__(
        self, ledger: SqliteLedgerStore, home: Path, exclude_globs: tuple[str, ...] = ()
    ) -> None:
        self.ledger = ledger
        self.home = home
        self.exclude_globs = exclude_globs

    def source(self, session_id: str) -> tuple[Path, Format, int] | None:
        with self.ledger.read_connection() as conn:
            row = conn.execute(
                "SELECT path, format, next_line FROM transcript_source WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return None if row is None else (Path(row[0]), row[1], int(row[2]))

    def sync(self, session: Session) -> SyncResult:
        """Link the session's log if needed, then copy any new part of it."""
        found = self.source(session.session_id)
        if found is None:
            located = locate(
                self.home, session.adapter, session.adapter_session_ref, session.session_id
            )
            if located is None:
                return SyncResult(False, None, 0)
            path, fmt = located
            # Claude's existing log may contain unrelated earlier conversation.
            # Start at its current EOF. Codex is linked only after the app logs
            # the task's returned Parallax session ID; skip through that marker.
            start = 0
            marker = None
            needle = session.session_id.encode()
            with path.open("rb") as stream:
                for i, line in enumerate(stream):
                    start = i + 1
                    if fmt == "codex" and marker is None and needle in line:
                        marker = start
            if marker is not None:
                start = marker
            now = clock.now()
            with self.ledger.write_transaction() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO transcript_source VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (session.session_id, str(path), fmt, start, start, now, now),
                )
            found = self.source(session.session_id)
            assert found is not None
        path, fmt, start = found
        try:
            size_lines = sum(1 for _ in path.open("rb"))
        except OSError:
            return SyncResult(True, str(path), 0)
        if size_lines < start:
            raise ValueError("source log was truncated; capture boundary cannot be reused")
        entries, next_line = READERS[fmt](path, start)
        now = clock.now()
        rows = []
        for e in entries:
            hidden = is_excluded(e.text, self.exclude_globs)
            rows.append(
                (
                    session.session_id,
                    e.line,
                    e.part,
                    e.at,
                    e.kind,
                    e.tool,
                    WITHHELD_MARK if hidden else e.text,
                    int(e.truncated),
                    int(hidden),
                    now,
                )
            )
        with self.ledger.write_transaction() as conn:
            before = conn.total_changes
            conn.executemany(
                "INSERT OR IGNORE INTO transcript_entry "
                "(session_id, line, part, at, kind, tool, text, truncated, withheld, captured_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            added = conn.total_changes - before
            conn.execute(
                "UPDATE transcript_source SET next_line = ?, updated_at = ? WHERE session_id = ?",
                (next_line, now, session.session_id),
            )
        lines = [e.line for e in entries]
        return SyncResult(
            True, str(path), added, min(lines) if lines else None, max(lines) if lines else None
        )

    def entries(
        self,
        session_ids: Iterable[str],
        kinds: Iterable[str] | None = None,
        query: str | None = None,
        limit: int | None = None,
        newest_first: bool = False,
    ) -> list[Captured]:
        ids = list(session_ids)
        if not ids:
            return []
        sql = (
            f"SELECT {_COLS} FROM transcript_entry WHERE session_id IN ({','.join('?' * len(ids))})"
        )
        args: list[object] = list(ids)
        wanted = list(kinds or [])
        if wanted:
            sql += f" AND kind IN ({','.join('?' * len(wanted))})"
            args += wanted
        if query:
            sql += " AND withheld = 0 AND text LIKE ? ESCAPE '\\'"
            escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            args.append(f"%{escaped}%")
        order = "DESC" if newest_first else "ASC"
        sql += f" ORDER BY COALESCE(at, '') {order}, line {order}, part {order}"
        if limit is not None:
            sql += " LIMIT ?"
            args.append(limit)
        with self.ledger.read_connection() as conn:
            return [_row(r) for r in conn.execute(sql, args).fetchall()]

    def purge(self, session_id: str) -> int:
        with self.ledger.write_transaction() as conn:
            deleted = conn.execute(
                "DELETE FROM transcript_entry WHERE session_id = ?", (session_id,)
            ).rowcount
            conn.execute("DELETE FROM transcript_source WHERE session_id = ?", (session_id,))
        return int(deleted)


# ----------------------------------------------------------------------- digest


@dataclass(frozen=True, slots=True)
class Digest:
    sections: list[tuple[str, str]]  # (label, text), in reading order
    stopped_mid_work: bool
    last_at: str | None
    reasoning_entries: int
    total_entries: int


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + " …"


def build_digest(captured: Sequence[Captured], *, budget_chars: int = 12_000) -> Digest | None:
    """Deterministic (no model) digest of one predecessor's captured log."""
    visible = [c for c in captured if not c.withheld]
    if not visible:
        return None
    sections: list[tuple[str, str]] = []
    last = visible[-1]
    later_text = any(c.kind == "assistant" for c in visible[-3:])
    stopped = (
        last.kind in ("tool_call", "tool_result", "thinking", "reasoning_summary")
        and not later_text
    )
    assistant = [c for c in visible if c.kind == "assistant"]
    if assistant:
        sections.append(("last thing it said", _clip(assistant[-1].text, 1_500)))
    requests = [c for c in visible if c.kind == "user"][-3:]
    for c in requests:
        sections.append(("person asked", _clip(c.text, 600)))
    reasoning: list[Captured] = []
    used = 0
    for c in reversed([c for c in visible if c.kind in REASONING_KINDS]):
        size = min(len(c.text), 2_500)
        if used + size > budget_chars and reasoning:
            break
        reasoning.append(c)
        used += size
    for c in reversed(reasoning):
        label = "its thinking" if c.kind == "thinking" else "its reasoning summary"
        sections.append((f"{label} ({c.at or 'time unknown'})", _clip(c.text, 2_500)))
    actions = [c for c in visible if c.kind == "tool_call"][-12:]
    if actions:
        sections.append(
            (
                "recent actions",
                "\n".join(
                    f"- {c.tool}: {_clip(c.text.replace(chr(10), ' '), 160)}" for c in actions
                ),
            )
        )
    if stopped:
        sections.insert(
            0, ("note", "it stopped in the middle of work (no final message after its last step)")
        )
    return Digest(
        sections,
        stopped,
        last.at,
        len([c for c in visible if c.kind in REASONING_KINDS]),
        len(captured),
    )


def consented(adapters: set[str], session: Session) -> bool:
    return session.adapter in adapters


def safe_sync(capture: TranscriptCapture, session: Session) -> SyncResult | str:
    """Capture must never break the app's work: report errors instead of raising."""
    try:
        return capture.sync(session)
    except (OSError, sqlite3.Error, ValueError) as exc:
        return f"{type(exc).__name__}: {exc}"
    except Exception as exc:
        return f"{type(exc).__name__}: {exc}"
