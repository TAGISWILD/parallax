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

import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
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

# Match URLs first so their contents aren't scanned as filenames. Path and filename
# matches can be extended to include spaces when the longer span is confirmed.
_URL = r"\b[a-zA-Z][a-zA-Z0-9+.-]*://(?:<redacted>@)?[^\s<>\"'`]+"
_PATH_TOKEN = re.compile(
    rf"(?P<url>{_URL})"
    r"|(?<![\w<])(?:[A-Za-z]:[\\/]|~[\\/]|/|\.{1,2}[\\/])?"
    r"[\w.@+-]+(?:[\\/][\w.@+-]+)+[\\/]?"
    r"|(?<![\w/\\.])\.[\w.-]+"
    r"|(?<![\w.@+/\\-])(?P<basename>[\w.+-]+)(?![\w.@+/\\-])"
)
_DELIMITER = re.compile(rf"(?P<url>{_URL})|\"[^\"\n]+\"|(?<!\w)'[^'\n]+'|`[^`\n]+`|[()\n]")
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


_DRIVE = re.compile(r"[A-Za-z]:/")


def _relative(token: str, paths: PathPolicy) -> str | None:
    """Root-relative POSIX path for a path written in a note, or ``None`` when it is
    outside the worktree.

    Notes can mention paths in either separator style whatever OS captured them, so this
    does not use ``os.path``: backslashes become ``/`` first, the comparison is plain
    string work, and case follows the probed filesystem. A Windows drive path is never
    inside a POSIX worktree (and the other way round).
    """
    t = token.replace("\\", "/")
    if t.startswith("~") or t.startswith("//"):
        return None  # home directory or network share
    root = str(paths.root).replace("\\", "/").rstrip("/") or "/"
    if t.startswith("/") or _DRIVE.match(t):
        if bool(_DRIVE.match(t)) != bool(_DRIVE.match(root)):
            return None
        norm_t, norm_root = posixpath.normpath(t), posixpath.normpath(root)
        key_t, key_root = (
            (norm_t, norm_root) if paths.case_sensitive else (norm_t.lower(), norm_root.lower())
        )
        if key_t == key_root:
            return "."
        prefix = key_root.rstrip("/") + "/"
        return norm_t[len(prefix) :] if key_t.startswith(prefix) else None
    rel = posixpath.normpath(t)
    if rel == ".." or rel.startswith("../"):
        return None  # climbs out of the worktree
    return rel


def _replacement(
    token: str, paths: PathPolicy, *, excluded_only: bool = False
) -> tuple[str, bool] | None:
    """(new text, counts as a redaction) for a path token, or ``None`` to keep it."""
    looks_absolute = bool(_ABSOLUTE.match(token))
    rel = _relative(token, paths)
    if rel is None:
        return ("<outside path>", True) if looks_absolute and not excluded_only else None
    if rel != "." and paths.is_excluded(rel):
        hidden = paths.token(rel) if paths.policy.hide_excluded_paths else "<excluded path>"
        return hidden, True
    if excluded_only:
        return None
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
    rel = _relative(candidate, paths)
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
    joined by spaces on the same line."""
    lefts, rights = [start], [end]
    pos = start
    for _ in range(max_words):
        word_end = pos
        while word_end > 0 and text[word_end - 1] == " ":
            word_end -= 1
        if word_end == pos or word_end == 0 or text[word_end - 1] in "\n\t\"'`(":
            break
        word_start = word_end
        while word_start > 0 and text[word_start - 1] not in " \n\t\"'`(":
            word_start -= 1
        lefts.append(word_start)
        pos = word_start
    pos = end
    for _ in range(max_words):
        word_start = pos
        while word_start < len(text) and text[word_start] == " ":
            word_start += 1
        if word_start == pos or word_start == len(text) or text[word_start] in "\n\t\"'`":
            break
        word_end = word_start
        while word_end < len(text) and text[word_end] not in " \n\t\"'`":
            word_end += 1
        rights.append(word_end)
        pos = word_end
    return lefts, rights


def _longer_path_span(
    text: str, start: int, end: int, floor: int, paths: PathPolicy, *, basename: bool
) -> tuple[int, int] | None:
    best = None
    lefts, rights = _word_edges(text, start, end)
    for left in lefts:
        if left < floor:
            continue
        for right in rights:
            if (left, right) == (start, end):
                continue
            candidate = text[left:right].rstrip(_TRAILING)
            # Check policy before probing the filesystem for spans in ordinary prose.
            if basename and (
                "/" in candidate or "\\" in candidate or not paths.is_excluded(candidate)
            ):
                continue
            if _confirmed(candidate, paths) and (best is None or right - left > best[1] - best[0]):
                best = (left, right)
    return best


def _extend_excluded(text: str, start: int, end: int, paths: PathPolicy) -> int:
    """After an excluded *directory*, hide the rest of the line.

    A directory exclusion such as ``private/**`` hides everything under it, whether or
    not it exists. In free text nothing reliably marks where such a path ends: spaces,
    commas, full stops and names of other real folders can all be part of a folder
    name. The end of the line is the one boundary a path practically never crosses,
    so the span runs to it. This over-hides prose after the path on the same line, by
    design; text on the following lines is kept. Excluded *files* never widen to
    the end of the line.
    """
    rel = _relative(text[start:end].rstrip(_TRAILING), paths)
    if rel is None or rel == "." or not paths.is_excluded(rel):
        return end
    if not paths.is_excluded(rel + "/parallax-probe"):
        return end  # an excluded file (.env), not a directory
    line_end = text.find("\n", end)
    line_end = len(text) if line_end == -1 else line_end
    while line_end > end and text[line_end - 1] in " \t\r":
        line_end -= 1
    return line_end


def _delimited_spans(text: str) -> list[tuple[int, int]]:
    """Find quoted and balanced parenthesized spans on each line, outer spans first."""
    spans = []
    openings: list[int] = []
    for match in _DELIMITER.finditer(text):
        if match.lastgroup == "url":
            continue
        delimiter = match.group()
        if delimiter == "(":
            openings.append(match.start())
        elif delimiter == ")":
            if openings:
                spans.append((openings.pop(), match.end()))
        elif delimiter == "\n":
            openings.clear()
        else:
            spans.append(match.span())
    return sorted(spans)


def _redact_delimited(text: str, paths: PathPolicy) -> tuple[str, int]:
    count = 0
    out: list[str] = []
    pos = 0
    for start, end in _delimited_spans(text):
        if start < pos:
            continue
        inner = text[start + 1 : end - 1].strip()
        if not inner or re.fullmatch(_URL, inner):
            continue
        # Delimiters identify the whole candidate, including names of deleted files.
        result = _replacement(inner, paths, excluded_only=True)
        if result is None:
            quoted = text[start] != "("
            candidate = re.sub(r":\d+(?::\d+)?$", "", inner)
            if quoted:
                candidate = candidate.rstrip(_TRAILING)
            if candidate != inner:
                result = _replacement(candidate, paths, excluded_only=True)
            if (
                result is None
                and quoted
                and (
                    re.search(r"[\\/]", candidate)
                    or candidate.startswith(".")
                    or _confirmed(candidate, paths)
                )
            ):
                result = _replacement(candidate, paths)
        if result is None:
            continue
        hidden, counted = result
        count += int(counted)
        out.append(text[pos : start + 1] + hidden + text[end - 1])
        pos = end
    out.append(text[pos:])
    return "".join(out), count


def _redact_paths(text: str, paths: PathPolicy) -> tuple[str, int]:
    text, count = _strip_prefixes(text, paths)
    text, n = _redact_delimited(text, paths)
    count += n
    out: list[str] = []
    pos = 0
    for match in _PATH_TOKEN.finditer(text):
        start, end = match.span()
        if start < pos:
            continue  # inside a span an earlier extension already consumed
        if match.lastgroup == "url":
            continue
        basename = match.lastgroup == "basename"
        best = _longer_path_span(text, start, end, pos, paths, basename=basename)
        start, end = best or (start, end)
        if not basename:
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
_ANCHOR_COLS = ", checkpoint_id, holder_generation_at_commit, holder_session_id_at_commit"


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
        checkpoint_id=row[11],
        holder_generation_at_commit=row[12],
        holder_session_id_at_commit=row[13],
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
                # Where the note stands, read inside this transaction: after the session's
                # latest checkpoint, under the task's current holder. A caller cannot set it.
                tip = conn.execute(
                    "SELECT checkpoint_id FROM checkpoint WHERE session_id = ? "
                    "ORDER BY seq DESC LIMIT 1",
                    (session_id,),
                ).fetchone()
                holder = conn.execute(
                    "SELECT holder_generation, holder_session_id FROM task WHERE task_id = ?",
                    (task_id,),
                ).fetchone()
                note = replace(
                    note,
                    checkpoint_id=None if tip is None else str(tip[0]),
                    holder_generation_at_commit=None if holder[1] is None else int(holder[0]),
                    holder_session_id_at_commit=None if holder[1] is None else str(holder[1]),
                )
            conn.execute(
                f"INSERT INTO working_note ({_COLS}{_ANCHOR_COLS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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
                    note.checkpoint_id,
                    note.holder_generation_at_commit,
                    note.holder_session_id_at_commit,
                ),
            )
        return note

    def for_task(self, task_id: str, limit: int | None = None) -> list[WorkingNote]:
        """Notes of a task, newest first."""
        anchors = _ANCHOR_COLS if self.ledger.contract_version >= 15 else ", NULL, NULL, NULL"
        sql = (
            f"SELECT {_COLS}{anchors} FROM working_note WHERE task_id = ? "
            "ORDER BY recorded_at DESC, rowid DESC"
        )
        args: tuple[Any, ...] = (task_id,)
        if limit is not None:
            sql += " LIMIT ?"
            args = (task_id, limit)
        with self.ledger.read_connection() as conn:
            return [_row(r) for r in conn.execute(sql, args).fetchall()]


def path_policy_for(
    root: Path, ledger: SqliteLedgerStore, config_dir: Path | None = None
) -> PathPolicy:
    """Path handling for one worktree root. Configuration (exclusions) is resolved from
    ``config_dir``, the caller's working directory, exactly as hook capture resolves it
    from the hook's ``cwd``, so a nested project's settings apply; paths stay relative
    to ``root``."""
    return PathPolicy(
        root,
        load_policy(config_dir or root),
        probe_case_sensitive(root),
        load_token_key(ledger.root),
    )


def add_explicit(
    ledger: SqliteLedgerStore,
    root: Path,
    task_id: str,
    text: str,
    author: str,
    session_id: str | None = None,
    *,
    config_dir: Path | None = None,
) -> WorkingNote | None:
    """A note written on purpose (CLI or MCP). Always allowed when Parallax is on.
    ``config_dir`` is the caller's working directory (defaults to ``root``)."""
    return NotesStore(ledger).add(
        task_id,
        text,
        path_policy_for(root, ledger, config_dir),
        source=NoteSource.EXPLICIT,
        author=author,
        session_id=session_id,
    )


def notes_for(store: object, task_id: str, limit: int) -> list[WorkingNote]:
    """Notes for a handoff from any ledger store; stores without notes give ``[]``."""
    if not isinstance(store, SqliteLedgerStore) or store.contract_version < 6:
        return []
    return NotesStore(store).for_task(task_id, limit)
