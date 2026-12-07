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

import hashlib
import io
import os
import re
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
TOOL_ACTIVITY = "Tool invoked; arguments and output withheld."


def _tool_name(value: object) -> str | None:
    if value is None:
        return None
    return str(value) if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.:-]{0,79}", str(value)) else "tool"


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
        _tool_name(tool),
        TOOL_ACTIVITY if kind == "tool_call" else str(text),
        bool(truncated),
        bool(withheld),
    )


def forget_in(conn: sqlite3.Connection, session_id: str) -> int:
    """Erase payloads and source path; keep a tombstone so old logs cannot relink."""
    row = conn.execute("SELECT adapter FROM session WHERE session_id=?", (session_id,)).fetchone()
    if row is None:
        raise ValueError("unknown session")
    deleted = conn.execute(
        "DELETE FROM transcript_entry WHERE session_id=?", (session_id,)
    ).rowcount
    if row[0] in {"claude_code", "codex"}:
        now = clock.now()
        conn.execute(
            "INSERT INTO transcript_source "
            "(session_id,path,format,start_line,next_line,linked_at,updated_at) "
            "VALUES (?, '', ?, 0, 0, ?, ?) ON CONFLICT(session_id) DO UPDATE SET "
            "path='', start_line=0, next_line=0, updated_at=excluded.updated_at, "
            "file_identity=NULL, prefix_bytes=NULL, prefix_sha256=NULL",
            (session_id, row[0], now, now),
        )
    else:
        conn.execute("DELETE FROM transcript_source WHERE session_id=?", (session_id,))
    return int(deleted)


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
        return None if row is None or row[0] == "" else (Path(row[0]), row[1], int(row[2]))

    def sync(self, session: Session) -> SyncResult:
        """Capture one immutable snapshot, verifying identity and consumed bytes."""
        with self.ledger.read_connection() as conn:
            forgotten = conn.execute(
                "SELECT 1 FROM transcript_source WHERE session_id=? AND path=''",
                (session.session_id,),
            ).fetchone()
        if forgotten:
            return SyncResult(False, None, 0)
        found = self.source(session.session_id)
        if found is None:
            located = locate(
                self.home, session.adapter, session.adapter_session_ref, session.session_id
            )
            if located is None:
                return SyncResult(False, None, 0)
            path, fmt = located
        else:
            path, fmt, _ = found
        # Parse exactly the bytes that were verified, never reopen the path for parsing.
        # Appends between snapshots are supported; any write during a snapshot
        # is rejected conservatively and can be retried.
        with path.open("rb") as stream:
            snapshot_before = os.fstat(stream.fileno())
            data = stream.read()
            after = os.fstat(stream.fileno())
        current = path.stat()
        identity = f"{snapshot_before.st_dev}:{snapshot_before.st_ino}"
        if (snapshot_before.st_dev, snapshot_before.st_ino) != (current.st_dev, current.st_ino) or (
            snapshot_before.st_size,
            snapshot_before.st_mtime_ns,
            snapshot_before.st_ctime_ns,
        ) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError("source log changed during capture; retry required")
        lines = io.BytesIO(data).readlines()
        if found is None:
            start = len(lines)
            if fmt == "codex":
                needle = session.session_id.encode()
                start = next((i + 1 for i, line in enumerate(lines) if needle in line), start)
            prefix_bytes = sum(map(len, lines[:start]))
            digest = hashlib.sha256(data[:prefix_bytes]).hexdigest()
            now = clock.now()
            with self.ledger.write_transaction() as conn:
                conn.execute(
                    "INSERT OR IGNORE INTO transcript_source "
                    "(session_id,path,format,start_line,next_line,linked_at,updated_at,"
                    "file_identity,prefix_bytes,prefix_sha256) VALUES (?,?,?,?,?,?,?,?,?,?)",
                    (
                        session.session_id,
                        str(path),
                        fmt,
                        start,
                        start,
                        now,
                        now,
                        identity,
                        prefix_bytes,
                        digest,
                    ),
                )
        with self.ledger.read_connection() as conn:
            boundary = conn.execute(
                "SELECT path,format,next_line,file_identity,prefix_bytes,prefix_sha256 "
                "FROM transcript_source WHERE session_id=?",
                (session.session_id,),
            ).fetchone()
        assert boundary is not None
        saved_path, saved_fmt, start, saved_identity, prefix_bytes, digest = boundary
        if saved_identity is None or prefix_bytes is None or digest is None:
            raise ValueError("source log has no verified boundary; start a new task/session")
        if (
            str(path) != saved_path
            or fmt != saved_fmt
            or identity != saved_identity
            or len(data) < prefix_bytes
            or hashlib.sha256(data[:prefix_bytes]).hexdigest() != digest
            or len(lines) < start
        ):
            raise ValueError(
                "source log identity or prefix changed; capture boundary cannot be reused"
            )
        entries, next_line = READERS[fmt](data, start)
        new_prefix_bytes = max(prefix_bytes, sum(map(len, lines[:next_line])))
        new_digest = hashlib.sha256(data[:new_prefix_bytes]).hexdigest()
        now = clock.now()
        rows = []
        for e in entries:
            # Tool payloads can contain secrets without naming an excluded path.
            # Results are never searchable; calls retain only activity metadata.
            hidden = e.kind == "tool_result" or is_excluded(e.text, self.exclude_globs)
            text = TOOL_ACTIVITY if e.kind == "tool_call" else e.text
            rows.append(
                (
                    session.session_id,
                    e.line,
                    e.part,
                    e.at,
                    e.kind,
                    _tool_name(e.tool),
                    WITHHELD_MARK if hidden else text,
                    int(e.truncated),
                    int(hidden),
                    now,
                )
            )
        with self.ledger.write_transaction() as conn:
            # Concurrent syncs must not roll the cursor or its integrity anchor back.
            updated = conn.execute(
                "UPDATE transcript_source SET next_line=?,updated_at=?,prefix_bytes=?,"
                "prefix_sha256=? WHERE session_id=? AND next_line=? AND file_identity=? "
                "AND prefix_bytes=? AND prefix_sha256=?",
                (
                    next_line,
                    now,
                    new_prefix_bytes,
                    new_digest,
                    session.session_id,
                    start,
                    saved_identity,
                    prefix_bytes,
                    digest,
                ),
            ).rowcount
            if not updated:
                raise ValueError("source capture boundary changed concurrently; retry required")
            before = conn.total_changes
            conn.executemany(
                "INSERT OR IGNORE INTO transcript_entry "
                "(session_id, line, part, at, kind, tool, text, truncated, withheld, captured_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            added = conn.total_changes - before
        captured_lines = [e.line for e in entries]
        return SyncResult(
            True,
            str(path),
            added,
            min(captured_lines) if captured_lines else None,
            max(captured_lines) if captured_lines else None,
        )

    def entries(
        self,
        session_ids: Iterable[str],
        kinds: Iterable[str] | None = None,
        query: str | None = None,
        limit: int | None = None,
        newest_first: bool = False,
    ) -> list[Captured]:
        from parallax.installer import load_capture_consent

        allowed = sorted(load_capture_consent(self.ledger.root.resolve()))
        ids = list(session_ids)
        if not ids or not allowed:
            return []
        # Legacy writers may have imported unrelated text. Preserve those rows
        # for recovery, but never deliver them without a verified source anchor.
        sql = (
            f"SELECT {_COLS} FROM transcript_entry WHERE session_id IN ({','.join('?' * len(ids))}) "
            "AND kind != 'tool_result' "
            "AND EXISTS (SELECT 1 FROM transcript_source AS source "
            "WHERE source.session_id=transcript_entry.session_id "
            "AND source.file_identity IS NOT NULL AND source.prefix_bytes IS NOT NULL "
            "AND source.prefix_sha256 IS NOT NULL)"
        )
        sql += (
            " AND EXISTS (SELECT 1 FROM session AS s WHERE s.session_id = "
            "transcript_entry.session_id AND s.adapter IN (" + ",".join("?" * len(allowed)) + "))"
        )
        args: list[object] = [*ids, *allowed]
        wanted = list(kinds or [])
        if wanted:
            sql += f" AND kind IN ({','.join('?' * len(wanted))})"
            args += wanted
        if query:
            sql += " AND kind != 'tool_call' AND withheld = 0 AND text LIKE ? ESCAPE '\\'"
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
            return forget_in(conn, session_id)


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
