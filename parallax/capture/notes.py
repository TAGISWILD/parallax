"""Working notes: capture, redaction and storage (decision D19).

Redaction runs **before persistence** (and delivery re-applies path exclusions before
egress, ``handoff.delivery``). It is a safeguard, not a guarantee (v5 §5):

* secrets: private key blocks, well-known token formats, bearer tokens, credentials in
  URLs, and values assigned to secret-looking names (``API_KEY=...``);
* paths: absolute paths inside the worktree become root-relative; paths outside it
  become ``<outside path>``; paths matching the exclusion globs become their opaque
  path token (or ``<excluded path>`` when policy hides tokens is off).

Long notes keep their start and their end (where agents usually summarise next steps)
and say they were truncated.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from parallax.capture.policy import (
    PathPolicy,
    glob_match,
    load_policy,
    load_token_key,
    probe_case_sensitive,
)
from parallax.contracts import clock, ids
from parallax.contracts.notes import MAX_NOTE_CHARS, NoteSource, WorkingNote
from parallax.contracts.store import InvalidRecordError, NotFoundError
from parallax.store.sqlite import SqliteLedgerStore

NOTE_HOOKS = frozenset({"Stop", "StopFailure"})
HEAD_CHARS = 1000
TRUNCATION_MARK = "\n[… note truncated …]\n"

_SECRET_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?(?:-----END [A-Z0-9 ]*PRIVATE KEY-----|\Z)",
            re.S,
        ),
        "<redacted private key>",
    ),
    (re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"), "<redacted token>"),
    (re.compile(r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}"), "<redacted token>"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "<redacted token>"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "<redacted token>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<redacted token>"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "<redacted token>"),
    (
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"),
        "<redacted token>",
    ),
    (re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 <redacted>"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s/:@]+:[^\s/@]+@"), r"\1<redacted>@"),
    (
        re.compile(
            r"(?im)\b([A-Z0-9_.-]*(?:secret|token|passw(?:or)?d|pwd|api[_-]?key|access[_-]?key|"
            r"private[_-]?key|client[_-]?secret|auth)[A-Z0-9_.-]*)(['\"]?\s*[=:]\s*)"
            # A quoted value is redacted whole: spaces and backslash escapes included, a
            # quote directly followed by a letter or digit (it's) is inside the value,
            # and an unterminated quote runs to the end of the line. A bare value ends at
            # whitespace.
            r"(?:\"(?:[^\"\\\n]|\\.|\"(?=\w))*(?:\"|$)"
            r"|'(?:[^'\\\n]|\\.|'(?=\w))*(?:'|$)"
            r"|[^\s'\"]{4,})"
        ),
        r"\1\2<redacted>",
    ),
)

# A path-like token: absolute (POSIX, Windows drive, home) or containing a separator,
# or a bare dotfile/extension name. Surrounding quotes and punctuation are not part of it.
# Spaces end a token; ``_extend`` widens it when a longer span is a real or excluded path.
_PATH_TOKEN = re.compile(
    r"(?<![\w<])(?:[A-Za-z]:[\\/]|~[\\/]|/|\.{1,2}[\\/])?"
    r"[\w.@+-]+(?:[\\/][\w.@+-]+)+[\\/]?"
    r"|(?<![\w/\\.])\.[\w.-]+"
)
_QUOTED = re.compile(r"\"([^\"\n]+)\"|'([^'\n]+)'|`([^`\n]+)`")
_ABSOLUTE = re.compile(r"[A-Za-z]:[\\/]|~[\\/]|/|\\\\")
_TRAILING = ".,;:)]"
_MAX_WORDS = 3  # words a path may span on either side of a detected token


@dataclass(frozen=True, slots=True)
class Redacted:
    text: str
    redactions: int
    original_chars: int
    truncated: bool


def _prefix(path: str, case_sensitive: bool) -> re.Pattern[str]:
    """A literal directory prefix, either separator, followed by a separator or a boundary."""
    parts = [re.escape(part) for part in re.split(r"[\\/]+", path.rstrip("\\/")) if part]
    lead = r"[\\/]+" if path[:1] in ("/", "\\") else ""
    body = lead + r"[\\/]+".join(parts)
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(body + r"(?P<sep>[\\/]+|(?=[\s\"'`)\],;:]|$))", flags)


def _strip_prefixes(text: str, paths: PathPolicy) -> tuple[str, int]:
    """Make the worktree root relative and the home directory ``~``, even when either
    contains spaces (the token scan alone would split them)."""
    count = 0
    roots = dict.fromkeys(str(r) for r in (paths.root, paths.root.resolve()))
    for root in roots:

        def to_relative(match: re.Match[str]) -> str:
            return "" if match.group("sep") else "."

        text, n = _prefix(root, paths.case_sensitive).subn(to_relative, text)
        count += n
    home = str(Path.home())
    if len(home) > 3:  # never strip a bare drive or "/"

        def to_home(match: re.Match[str]) -> str:
            return "~/" if match.group("sep") else "~"

        text, n = _prefix(home, paths.case_sensitive).subn(to_home, text)
        count += n
    return text, count


def _replacement(token: str, paths: PathPolicy) -> tuple[str, bool] | None:
    """(new text, counts as a redaction) for a path token, or ``None`` to keep it."""
    looks_absolute = bool(_ABSOLUTE.match(token))
    rel = None if token.startswith("~") else paths.relativise(token)
    if rel is None:
        return ("<outside path>", True) if looks_absolute else None
    if rel != "." and paths.is_excluded(rel):
        hidden = paths.token(rel) if paths.policy.hide_excluded_paths else "<excluded path>"
        return hidden, True
    if looks_absolute and rel != token:
        return rel, True  # private directory names (home, user) are not shared
    if "\\" in token and rel != token:
        return rel, False  # the same path with portable separators
    return None


def _excluded_with_spaces(rel: str, paths: PathPolicy) -> bool:
    """Excluded by a glob that itself contains a space. Only such a glob can make a span
    with spaces an excluded path; any other match is prose that ends in a file name."""
    return any(
        " " in glob and glob_match(rel, glob, case_sensitive=paths.case_sensitive)
        for glob in paths.policy.exclude_globs
    )


def _confirmed(candidate: str, paths: PathPolicy) -> bool:
    """A span with spaces is a path when it names something that exists, or matches an
    exclusion glob that contains a space."""
    rel = None if candidate.startswith("~") else paths.relativise(candidate)
    if rel is not None and rel != "." and _excluded_with_spaces(rel, paths):
        return True
    try:
        if rel is not None:
            return (paths.root / rel).exists()
        return Path(candidate).expanduser().exists()
    except (OSError, ValueError):
        return False


def _word_edges(
    text: str, start: int, end: int, max_words: int = _MAX_WORDS
) -> tuple[list[int], list[int]]:
    """Starts of up to ``max_words`` words before ``start`` and ends after ``end``,
    joined by single spaces on the same line."""
    lefts, rights = [start], [end]
    pos = start
    for _ in range(max_words):
        if pos < 2 or text[pos - 1] != " " or text[pos - 2] in " \n\"'`(":
            break
        word_start = pos - 1
        while word_start > 0 and text[word_start - 1] not in " \n\t\"'`(":
            word_start -= 1
        lefts.append(word_start)
        pos = word_start
    pos = end
    for _ in range(max_words):
        if pos + 1 >= len(text) or text[pos] != " " or text[pos + 1] in " \n\"'`":
            break
        word_end = pos + 1
        while word_end < len(text) and text[word_end] not in " \n\t\"'`":
            word_end += 1
        rights.append(word_end)
        pos = word_end
    return lefts, rights


_PATH_WORD = re.compile(r"[\\/]|\.[A-Za-z0-9]{1,8}[.,;:)\]]*$")
_CLAUSE_END = re.compile(r"[,;.!?:]$")
_MAX_EXCLUDED_WORDS = 6  # how far an excluded directory may reach across spaces


def _starts_other_path(word: str, paths: PathPolicy) -> bool:
    """Whether a path-looking word begins a separate path: absolute, or its first
    folder exists at the worktree root (``docs/readme.md``)."""
    word = word.strip("\"'`([").rstrip(_TRAILING)
    if _ABSOLUTE.match(word):
        return True
    first = re.split(r"[\\/]", word, maxsplit=1)[0]
    if not first or first in (".", ".."):
        return False
    try:
        return (paths.root / first).is_dir()
    except (OSError, ValueError):
        return False


def _extend_excluded(text: str, start: int, end: int, paths: PathPolicy) -> int:
    """Widen an excluded span over the words that continue its path.

    A directory exclusion such as ``private/**`` hides everything under it, whether or
    not it exists, so ``private/customer success files/x.txt`` must not leave
    ``success files/x.txt``. Prose and folder names with spaces cannot be told apart, so
    this leans towards hiding: within ``_MAX_EXCLUDED_WORDS`` words, the span reaches the
    last word that looks like a path (a separator or a file extension) while it stays
    excluded, hiding the words between. It stops at a clause boundary (a word ending in
    ``, ; . ! ? :``) and before a word that starts a different real path.
    """
    rel = paths.relativise(text[start:end].rstrip(_TRAILING))
    if rel is None or rel == "." or not paths.is_excluded(rel):
        return end
    if not paths.is_excluded(rel + "/parallax-probe"):
        return end  # an excluded file (.env), not a directory: nothing continues it
    _lefts, rights = _word_edges(text, start, end, _MAX_EXCLUDED_WORDS)
    if _CLAUSE_END.search(text[start:end]):
        return end
    for right in rights[1:]:
        word = text[text.rfind(" ", start, right) + 1 : right]
        if _PATH_WORD.search(word):
            if _starts_other_path(word, paths):
                break
            wider = paths.relativise(text[start:right].rstrip(_TRAILING))
            if wider is None or not paths.is_excluded(wider):
                break
            end = right
        if _CLAUSE_END.search(word):
            break
    return end


def _redact_quoted(text: str, paths: PathPolicy) -> tuple[str, int]:
    """A quoted span is one path when it looks like one, so spaces never split it."""
    count = 0

    def replace(match: re.Match[str]) -> str:
        nonlocal count
        group = next(i for i in (1, 2, 3) if match.group(i) is not None)
        inner = match.group(group)
        candidate = re.sub(r":\d+(?::\d+)?$", "", inner.strip()).rstrip(_TRAILING)
        if not (
            re.search(r"[\\/]", candidate)
            or candidate.startswith(".")
            or _confirmed(candidate, paths)
        ):
            return match.group(0)
        result = _replacement(candidate, paths)
        if result is None:
            return match.group(0)
        hidden, counted = result
        count += int(counted)
        quote = match.group(0)[0]
        return quote + hidden + quote

    return _QUOTED.sub(replace, text), count


def _redact_paths(text: str, paths: PathPolicy) -> tuple[str, int]:
    text, count = _strip_prefixes(text, paths)
    text, n = _redact_quoted(text, paths)
    count += n
    out: list[str] = []
    pos = 0
    for match in _PATH_TOKEN.finditer(text):
        if match.start() < pos:
            continue  # inside a span an earlier extension already consumed
        if "://" in text[max(0, match.start() - 8) : match.start() + 3]:
            continue  # part of a URL, not a filesystem path
        best: tuple[int, int] | None = None
        lefts, rights = _word_edges(text, match.start(), match.end())
        for left in lefts:
            if left < pos:
                continue
            for right in rights:
                candidate = text[left:right].rstrip(_TRAILING)
                if (left, right) == (match.start(), match.end()) or not _confirmed(
                    candidate, paths
                ):
                    continue
                if best is None or right - left > best[1] - best[0]:
                    best = (left, right)
        start, end = best or (match.start(), match.end())
        end = _extend_excluded(text, start, end, paths)
        raw = text[start:end]
        token = raw.rstrip(_TRAILING)
        result = _replacement(token, paths)
        if result is None:
            if best is not None:
                out.append(text[pos:end])  # a real path written with spaces: keep it whole
                pos = end
            continue
        hidden, counted = result
        count += int(counted)
        out.append(text[pos:start] + hidden + raw[len(token) :])
        pos = end
    out.append(text[pos:])
    return "".join(out), count


def redact(text: str, paths: PathPolicy) -> Redacted:
    original = len(text)
    count = 0
    for pattern, replacement in _SECRET_PATTERNS:
        text, n = pattern.subn(replacement, text)
        count += n
    text, n = _redact_paths(text, paths)
    count += n
    text = text.strip()
    truncated = len(text) > MAX_NOTE_CHARS
    if truncated:
        tail = MAX_NOTE_CHARS - HEAD_CHARS - len(TRUNCATION_MARK)
        text = text[:HEAD_CHARS] + TRUNCATION_MARK + text[-tail:]
    return Redacted(text, count, original, truncated)


def agent_note_text(hook_name: str, payload: Mapping[str, Any]) -> str | None:
    """The agent's own final message for the turn, when the payload carries it."""
    if hook_name not in NOTE_HOOKS:
        return None
    value = payload.get("last_assistant_message")
    return value if isinstance(value, str) and value.strip() else None


_COLS = (
    "note_id, task_id, session_id, source, hook, author, text, original_chars, truncated, "
    "redactions, recorded_at"
)


def _row(row: tuple[Any, ...]) -> WorkingNote:
    return WorkingNote(
        note_id=row[0],
        task_id=row[1],
        session_id=row[2],
        source=NoteSource(row[3]),
        hook=row[4],
        author=row[5],
        text=row[6],
        original_chars=int(row[7]),
        truncated=bool(row[8]),
        redactions=int(row[9]),
        recorded_at=row[10],
    )


class NotesStore:
    """Working notes in the ledger database (shares its write lock)."""

    def __init__(self, ledger: SqliteLedgerStore) -> None:
        if ledger.contract_version < 6:
            raise InvalidRecordError("the store predates working notes (contract v6)")
        self.ledger = ledger

    def add(
        self,
        task_id: str,
        text: str,
        paths: PathPolicy,
        *,
        source: NoteSource,
        author: str,
        session_id: str | None = None,
        hook: str | None = None,
    ) -> WorkingNote | None:
        """Redact and store a note. Returns ``None`` when nothing is left to store."""
        cleaned = redact(text, paths)
        if not cleaned.text:
            return None
        note = WorkingNote(
            ids.new_id(),
            task_id,
            session_id,
            source,
            hook,
            author,
            cleaned.text,
            cleaned.original_chars,
            cleaned.truncated,
            cleaned.redactions,
            clock.now(),
        )
        with self.ledger.write_transaction() as conn:
            if conn.execute("SELECT 1 FROM task WHERE task_id = ?", (task_id,)).fetchone() is None:
                raise NotFoundError(f"unknown task {task_id}")
            if session_id is not None:
                row = conn.execute(
                    "SELECT task_id FROM session WHERE session_id = ?", (session_id,)
                ).fetchone()
                if row is None or row[0] != task_id:
                    raise InvalidRecordError("the session does not belong to the task")
            conn.execute(
                f"INSERT INTO working_note ({_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    note.note_id,
                    note.task_id,
                    note.session_id,
                    note.source.value,
                    note.hook,
                    note.author,
                    note.text,
                    note.original_chars,
                    int(note.truncated),
                    note.redactions,
                    note.recorded_at,
                ),
            )
        return note

    def for_task(self, task_id: str, limit: int | None = None) -> list[WorkingNote]:
        """Notes of a task, newest first."""
        sql = f"SELECT {_COLS} FROM working_note WHERE task_id = ? ORDER BY recorded_at DESC, rowid DESC"
        args: tuple[Any, ...] = (task_id,)
        if limit is not None:
            sql += " LIMIT ?"
            args = (task_id, limit)
        with self.ledger.read_connection() as conn:
            return [_row(r) for r in conn.execute(sql, args).fetchall()]


def path_policy_for(root: Path, ledger: SqliteLedgerStore) -> PathPolicy:
    """The capture policy's path handling for one worktree root."""
    return PathPolicy(
        root, load_policy(root), probe_case_sensitive(root), load_token_key(ledger.root)
    )


def add_explicit(
    ledger: SqliteLedgerStore,
    root: Path,
    task_id: str,
    text: str,
    author: str,
    session_id: str | None = None,
) -> WorkingNote | None:
    """A note written on purpose (CLI or MCP). Always allowed when Parallax is on."""
    return NotesStore(ledger).add(
        task_id,
        text,
        path_policy_for(root, ledger),
        source=NoteSource.EXPLICIT,
        author=author,
        session_id=session_id,
    )


def notes_for(store: object, task_id: str, limit: int) -> list[WorkingNote]:
    """Notes for a handoff from any ledger store; stores without notes give ``[]``."""
    if not isinstance(store, SqliteLedgerStore) or store.contract_version < 6:
        return []
    return NotesStore(store).for_task(task_id, limit)
