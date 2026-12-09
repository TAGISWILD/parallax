"""The evidence boundary of an accepted handoff (task-scoped handoff retrieval).

Read-only: persisted records only. Nothing here synchronises transcripts, commits a
checkpoint, observes a worktree or records an applicability result.

The boundary is the handoff's selected checkpoint and the ancestry that ownership
recorded at commit time can prove (never wall-clock order):

* the selected checkpoint's own holding period up to that checkpoint, then
* the checkpoint each earlier handoff selected, and its holding period, back to
  generation 0.

Where ownership cannot be proven (legacy rows, non-holder captures), only the
explicitly selected checkpoint is kept and the walk stops.

Eligible sources are checkpoint actions, the newest non-withdrawn understanding
revision carried by a checkpoint inside the boundary, working notes and stored
observation metadata. A note is eligible only when contract v15 anchored it: it
names the checkpoint that was its session's latest when it was written, and the
task's holder then. It must be anchored to a checkpoint inside the boundary, by
the session that held the task at that time. A note without an anchor (written
before v15, or by no session) cannot be placed from timestamps and is left out.

Source references are ``checkpoint:<id>#actions[<n>]`` and
``understanding:<id>#<field path>``. They name records; they grant no access.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any

from parallax.contracts.records import (
    ActionOutcome,
    Coverage,
    EventKind,
    Handoff,
    Outcome,
    Session,
    Task,
)
from parallax.contracts.store import weakest_coverage
from parallax.contracts.understanding import (
    WITHHELD_MARK,
    Approach,
    EvidenceRef,
    Gap,
    UnderstandingContent,
    decode_content,
)
from parallax.handoff.delivery import Field, is_excluded
from parallax.store import codec
from parallax.store.sqlite import SqliteLedgerStore

MAX_SCAN_RECORDS = 250
MAX_SCAN_BYTES = 2 * 1024 * 1024

_META = (
    "checkpoint_id, session_id, seq, request_seq, source_last, coverage, observation_id, "
    "committed_at, holder_generation_at_commit, holder_session_id_at_commit, "
    "length(CAST(actions_json AS BLOB))"
)


@dataclass
class Scan:
    """The shared ceiling on persisted content read for one request."""

    records: int = 0
    size: int = 0
    reached: bool = False

    def admit(self, size: int) -> bool:
        if self.reached or self.records + 1 > MAX_SCAN_RECORDS or self.size + size > MAX_SCAN_BYTES:
            self.reached = True  # stop: skipping ahead would not be a deterministic prefix
            return False
        self.records += 1
        self.size += size
        return True


@dataclass(frozen=True, slots=True)
class BoundaryCheckpoint:
    checkpoint_id: str
    session_id: str
    seq: int
    source_last: str | None
    coverage: Coverage
    observation_id: str | None
    actions: tuple[ActionOutcome, ...]
    generation: int | None = None


@dataclass(frozen=True, slots=True)
class NoteRecord:
    note_id: str
    session_id: str
    author: str
    source: str
    text: str
    checkpoint_id: str  # the anchor: the session's latest checkpoint when it was written


@dataclass(frozen=True, slots=True)
class Boundary:
    handoff: Handoff
    task: Task
    selected_request_seq: int
    current_request_seq: int
    lineage: tuple[BoundaryCheckpoint, ...]  # nearest to the selected checkpoint first
    sessions: Mapping[str, Session]
    ancestry_proven: bool
    heads: frozenset[str] = frozenset()  # each segment's selected checkpoint
    notes: tuple[NoteRecord, ...] = ()


@dataclass(frozen=True, slots=True)
class RevisionHead:
    understanding_id: str
    session_id: str
    author: str
    distance: int  # of its carrier from the selected checkpoint
    withheld: tuple[str, ...]
    size: int  # of its content, charged to the scan when loaded


@dataclass(frozen=True, slots=True)
class Revision:
    head: RevisionHead
    content: UnderstandingContent


@dataclass(frozen=True, slots=True)
class Citation:
    """What an author cited. Distinct from the unit's own source reference."""

    cites: str
    state: str  # "resolved" | "unverified" | "unavailable"
    ref: str | None = None


@dataclass(frozen=True, slots=True)
class Unit:
    """One whole piece of evidence: never split from its outcome, reason or citations."""

    ref: str
    type: str
    field: Field
    session_id: str
    by: str
    text: str
    search_text: str
    paths: tuple[str, ...]
    order: tuple[int, int]  # (distance from the selected checkpoint, position)
    outcome: str | None = None
    citations: tuple[Citation, ...] = ()
    run_key: str | None = None  # identifies repeat runs of one test command
    timing: str | None = None  # a note's place relative to its checkpoint

    def view(self) -> dict[str, Any]:
        out: dict[str, Any] = {"type": self.type, "ref": self.ref, "by": self.by, "text": self.text}
        if self.outcome is not None:
            out["outcome"] = self.outcome
        if self.timing is not None:
            out["timing"] = self.timing
        if self.citations:
            out["citations"] = [
                {"cites": c.cites, "state": c.state, **({"ref": c.ref} if c.ref else {})}
                for c in self.citations
            ]
        return out


# ----------------------------------------------------------------- the boundary


def find_handoff(ledger: SqliteLedgerStore, handoff_id: str) -> Handoff | None:
    with ledger.read_connection() as conn:
        row = conn.execute(
            "SELECT task_id FROM handoff WHERE handoff_id = ?", (handoff_id,)
        ).fetchone()
    if row is None:
        return None
    return next((h for h in ledger.handoffs(str(row[0])) if h.handoff_id == handoff_id), None)


def _meta(conn: sqlite3.Connection, checkpoint_id: str) -> tuple[Any, ...] | None:
    row = conn.execute(
        f"SELECT {_META} FROM checkpoint WHERE checkpoint_id = ?", (checkpoint_id,)
    ).fetchone()
    return None if row is None else tuple(row)


def _admit(conn: sqlite3.Connection, row: tuple[Any, ...], scan: Scan) -> BoundaryCheckpoint | None:
    if not scan.admit(int(row[10])):
        return None
    actions = conn.execute(
        "SELECT actions_json FROM checkpoint WHERE checkpoint_id = ?", (row[0],)
    ).fetchone()[0]
    return BoundaryCheckpoint(
        checkpoint_id=str(row[0]),
        session_id=str(row[1]),
        seq=int(row[2]),
        source_last=None if row[4] is None else str(row[4]),
        coverage=Coverage(row[5]),
        observation_id=None if row[6] is None else str(row[6]),
        actions=codec.decode_actions(str(actions)),
        generation=None if row[8] is None else int(row[8]),
    )


def load_boundary(ledger: SqliteLedgerStore, handoff: Handoff, scan: Scan) -> Boundary:
    """Walk the proven ancestry inside one read snapshot, bounded by ``scan``."""
    with ledger.read_snapshot() as conn:
        task = ledger.task(handoff.task_id)
        handoffs = {h.resulting_generation: h for h in ledger.handoffs(task.task_id)}
        sessions = {s.session_id: s for s in ledger.sessions(task.task_id)}
        current_request_seq = len(ledger.requests(task.task_id))
        row = _meta(conn, handoff.selected_checkpoint_id)
        if row is None or row[1] != handoff.source_session_id or row[1] not in sessions:
            raise LookupError("the selected checkpoint is not available")
        selected_request_seq = int(row[3])
        lineage: list[BoundaryCheckpoint] = []
        seen: set[str] = set()
        heads: set[str] = set()
        proven = True
        while row is not None and not scan.reached:
            session_id, seq, generation, holder = str(row[1]), int(row[2]), row[8], row[9]
            if generation is None or holder != session_id:
                # No provable holding period: keep only what was explicitly selected.
                proven = False
                only = _admit(conn, row, scan)
                if only is not None and only.checkpoint_id not in seen:
                    lineage.append(only)
                    heads.add(only.checkpoint_id)
                break
            rows = conn.execute(
                f"SELECT {_META} FROM checkpoint WHERE session_id = ? AND seq <= ? "
                "AND holder_generation_at_commit = ? AND holder_session_id_at_commit = ? "
                "ORDER BY seq DESC LIMIT ?",
                (session_id, seq, generation, session_id, MAX_SCAN_RECORDS + 1),
            ).fetchall()
            for item in rows:
                if item[0] in seen:
                    continue
                checkpoint = _admit(conn, tuple(item), scan)
                if checkpoint is None:
                    break
                seen.add(checkpoint.checkpoint_id)
                lineage.append(checkpoint)
                if item[0] == row[0]:
                    heads.add(checkpoint.checkpoint_id)
            if scan.reached or int(generation) == 0:
                break
            earlier = handoffs.get(int(generation))
            if earlier is None or earlier.successor_session_id != session_id:
                proven = False
                break
            row = _meta(conn, earlier.selected_checkpoint_id)
            if (
                row is None
                or row[1] != earlier.source_session_id
                or row[1] not in sessions
                or row[0] in seen
            ):
                proven = False
                break
        notes = _load_notes(ledger, conn, task.task_id, lineage, scan)
        return Boundary(
            handoff,
            task,
            selected_request_seq,
            current_request_seq,
            tuple(lineage),
            sessions,
            proven,
            frozenset(heads),
            notes,
        )


def _load_notes(
    ledger: SqliteLedgerStore,
    conn: sqlite3.Connection,
    task_id: str,
    lineage: list[BoundaryCheckpoint],
    scan: Scan,
) -> tuple[NoteRecord, ...]:
    """Notes anchored inside the boundary, by the session that held the task then.

    The anchor is a checkpoint of the note's own session, so a note written after the
    handoff by a displaced session names a different holder and is left out, as is a
    note whose anchor lies outside the boundary or that has no anchor at all.
    """
    if ledger.contract_version < 15 or not lineage or scan.reached:
        return ()
    by_id = {c.checkpoint_id: c for c in lineage}
    marks = ", ".join("?" for _ in by_id)
    rows = conn.execute(
        "SELECT note_id, session_id, author, source, text, checkpoint_id, "
        "holder_generation_at_commit, holder_session_id_at_commit, length(CAST(text AS BLOB)) "
        f"FROM working_note WHERE task_id = ? AND checkpoint_id IN ({marks}) "
        "AND session_id IS NOT NULL AND holder_session_id_at_commit = session_id "
        "ORDER BY rowid DESC LIMIT ?",
        (task_id, *by_id, MAX_SCAN_RECORDS + 1),
    ).fetchall()
    found: list[NoteRecord] = []
    for row in rows:
        anchor = by_id[str(row[5])]
        if anchor.session_id != row[1] or anchor.generation != row[6]:
            continue  # written in another holding period than its anchor's
        if not scan.admit(int(row[8])):
            break
        found.append(
            NoteRecord(
                str(row[0]),
                str(row[1]),
                str(row[2]),
                str(row[3]),
                str(row[4]),
                anchor.checkpoint_id,
            )
        )
    return tuple(found)


def revision_head(ledger: SqliteLedgerStore, boundary: Boundary) -> RevisionHead | None:
    """Which revision the boundary selects: the newest non-withdrawn one it carries,
    never a later one.

    Metadata only, outside the scan budget, so the answer does not depend on how much
    of the budget the ancestry used. Delivery re-reads it to notice a withdrawal.
    """
    if ledger.contract_version < 7 or not boundary.lineage:
        return None
    carriers = [c.checkpoint_id for c in boundary.lineage]
    marks = ", ".join("?" for _ in carriers)
    with ledger.read_connection() as conn:
        row = conn.execute(
            "SELECT understanding_id, session_id, author, checkpoint_id, withheld_json, "
            "length(CAST(content_json AS BLOB)) FROM understanding_revision "
            f"WHERE task_id = ? AND withdrawn_at IS NULL AND checkpoint_id IN ({marks}) "
            "ORDER BY revision_no DESC LIMIT 1",
            (boundary.task.task_id, *carriers),
        ).fetchone()
    if row is None:
        return None
    return RevisionHead(
        understanding_id=str(row[0]),
        session_id=str(row[1]),
        author=str(row[2]),
        distance=carriers.index(str(row[3])),
        withheld=tuple(str(v) for v in json.loads(str(row[4]))),
        size=int(row[5]),
    )


def load_revision(
    ledger: SqliteLedgerStore, head: RevisionHead | None, scan: Scan
) -> Revision | None:
    """The selected revision's content, if the scan budget admits it."""
    if head is None or not scan.admit(head.size):
        return None
    with ledger.read_connection() as conn:
        row = conn.execute(
            "SELECT content_json FROM understanding_revision "
            "WHERE understanding_id = ? AND withdrawn_at IS NULL",
            (head.understanding_id,),
        ).fetchone()
    if row is None or row[0] is None:
        return None
    return Revision(head, decode_content(str(row[0])))


# ------------------------------------------------------------- coverage records


def observation(ledger: SqliteLedgerStore, boundary: Boundary) -> dict[str, Any] | None:
    """The stored observation nearest the selected checkpoint. Nothing is scanned."""
    for index, checkpoint in enumerate(boundary.lineage):
        if checkpoint.observation_id is None:
            continue
        with ledger.read_connection() as conn:
            row = conn.execute(
                "SELECT worktree_id, ended_at, head_end, stability, omitted_count "
                "FROM worktree_observation WHERE observation_id = ?",
                (checkpoint.observation_id,),
            ).fetchone()
        if row is None or row[0] != boundary.sessions[checkpoint.session_id].worktree_id:
            return None
        return {
            "observation_id": checkpoint.observation_id,
            "observed_at": str(row[1]),
            "head": None if row[2] is None else str(row[2]),
            "stability": str(row[3]),
            "omitted_entries": int(row[4]),
            "at_selected_checkpoint": index == 0,
        }
    return None


def _covered(source_last: str | None) -> int:
    """The local event number a hook checkpoint ends at (``capture.checkpoints``)."""
    head = (source_last or "").split(":", 1)[0]
    return int(head[1:]) if head.startswith("L") and head[1:].isdigit() else 0


def coverage(ledger: SqliteLedgerStore, boundary: Boundary) -> tuple[Coverage, bool]:
    """(weakest coverage, whether captured events lie outside the boundary's checkpoints)."""
    covered: dict[str, int] = {}
    for c in boundary.lineage:
        covered[c.session_id] = max(covered.get(c.session_id, 0), _covered(c.source_last))
    values = [c.coverage for c in boundary.lineage]
    outside = False
    for session_id, end in covered.items():
        values.append(ledger.coverage(session_id)[0])
        with ledger.read_connection() as conn:
            outside = outside or (
                conn.execute(
                    "SELECT 1 FROM captured_event WHERE session_id = ? AND local_seq > ? LIMIT 1",
                    (session_id, end),
                ).fetchone()
                is not None
            )
    return (weakest_coverage(*values) if values else Coverage.UNKNOWN), outside


# ------------------------------------------------------------------------ units


def _action_unit(boundary: Boundary, index: int, checkpoint: BoundaryCheckpoint, n: int) -> Unit:
    action = checkpoint.actions[n]
    test = action.test
    paths: tuple[str, ...] = ()
    run_key = None
    if test is not None:
        kind, field = "test_run", Field.TESTS
        scope = [s for s in (test.scope or "").split("\n") if s and s != "."]
        paths = tuple(scope)
        shown = ", ".join(scope) if scope else "(whole suite)"
        outcome = test.outcome
        code = "not recorded" if test.exit_code is None else str(test.exit_code)
        text = f"test run {test.program} {shown}: {outcome.value}, exit code {code}"
        words = f"test {test.program} {' '.join(scope)} {outcome.value}"
        run_key = test.command_digest or f"{test.program} {test.scope}"
    else:
        field, outcome = Field.ACTIONS, action.outcome
        target = action.target
        if action.kind is EventKind.FILE_EDITED:
            kind, paths = "file_edit", (target,) if target else ()
            text = f"file edit {target or '(target not recorded)'}: {outcome.value}"
            words = f"edit {target or ''} {outcome.value}"
        elif action.kind is EventKind.TURN_FAILED:
            kind, text = "turn_failure", "the agent's turn failed"
            words = "turn failed"
        else:
            kind = "command"
            text = f"command {target or '(not recorded)'}: {outcome.value}"
            words = f"command {target or ''} {outcome.value}"
    return Unit(
        ref=f"checkpoint:{checkpoint.checkpoint_id}#actions[{n}]",
        type=kind,
        field=field,
        session_id=checkpoint.session_id,
        by=boundary.sessions[checkpoint.session_id].adapter,
        text=text,
        search_text=words,
        paths=paths,
        order=(index, -n),
        outcome=outcome.value,
        run_key=run_key,
    )


def _citations(refs: tuple[EvidenceRef, ...], boundary: Boundary) -> tuple[Citation, ...]:
    inside = {c.checkpoint_id for c in boundary.lineage}
    noted = {n.note_id for n in boundary.notes}
    out = []
    for e in refs:
        cites = f"{e.kind.value}:{e.ref}"
        if e.kind.value == "checkpoint" and e.ref in inside:
            out.append(Citation(cites, "resolved", f"checkpoint:{e.ref}"))
        elif e.kind.value == "note" and e.ref in noted:
            out.append(Citation(cites, "resolved", f"note:{e.ref}"))
        elif e.kind.value in {"checkpoint", "note"}:
            out.append(Citation(cites, "unavailable"))
        else:
            out.append(Citation(cites, "unverified"))  # free text, not a resolvable record
    return tuple(out)


def _revision_units(boundary: Boundary, revision: Revision) -> list[Unit]:
    c, head = revision.content, revision.head
    out: list[Unit] = []

    def add(
        path: str,
        kind: str,
        value: str | Gap,
        text: str | None = None,
        refs: tuple[EvidenceRef, ...] = (),
    ) -> None:
        if isinstance(value, Gap) or value == WITHHELD_MARK or path in head.withheld:
            return
        body = text or value
        cited = " ".join(e.ref for e in refs)
        out.append(
            Unit(
                ref=f"understanding:{head.understanding_id}#{path}",
                type=kind,
                field=Field.UNDERSTANDING,
                session_id=head.session_id,
                by=head.author,
                text=body,
                search_text=f"{body} {cited}",
                paths=tuple(e.ref for e in refs),
                order=(head.distance, len(out)),
                citations=_citations(refs, boundary),
            )
        )

    def reason(value: str | Gap) -> str:
        return f"[{value.value}]" if isinstance(value, Gap) else value

    add("goal", "goal_as_read", c.goal)
    add("summary", "summary", c.summary)
    for i, claim in enumerate(c.claims):
        add(
            f"claims[{i}]",
            "claim",
            claim.text,
            f"{claim.status.value} (author's label): {claim.text}",
            claim.evidence,
        )
    if isinstance(c.approach, Approach):
        add(
            "approach",
            "chosen_approach",
            c.approach.text,
            f"{c.approach.text} (why: {reason(c.approach.rationale)})",
        )
    for i, rejected in enumerate(c.rejected):
        add(
            f"rejected[{i}]",
            "rejected_approach",
            rejected.text,
            f"rejected: {rejected.text} (why: {rejected.reason})",
        )
    for i, failed in enumerate(c.failed_attempts):
        add(
            f"failed_attempts[{i}]",
            "failed_attempt",
            failed.text,
            f"failed attempt: {failed.text} (outcome: {failed.outcome})",
        )
    for i, uncertainty in enumerate(c.uncertainties):
        add(f"uncertainties[{i}]", "uncertainty", uncertainty)
    add("next_action", "intended_next_action", c.next_action)
    add("next_verification", "proposed_verification", c.next_verification)
    return out


def _note_units(boundary: Boundary) -> list[Unit]:
    index = {c.checkpoint_id: i for i, c in enumerate(boundary.lineage)}
    return [
        Unit(
            ref=f"note:{note.note_id}",
            type="working_note",
            field=Field.NOTES,
            session_id=note.session_id,
            by=note.author,
            text=note.text,
            search_text=note.text,
            paths=(),
            order=(index[note.checkpoint_id], 500),
            # After its segment's selected checkpoint: it may describe work that state lacks.
            timing=(
                "after_selected_checkpoint"
                if note.checkpoint_id in boundary.heads
                else "before_selected_checkpoint"
            ),
        )
        for note in boundary.notes
    ]


def units(
    boundary: Boundary,
    revision: Revision | None,
    fields: frozenset[Field],
    globs: Mapping[str, tuple[str, ...] | None],
) -> list[Unit]:
    """Approved, non-excluded units. Filtering happens here, before any ranking.

    ``globs[session_id]`` is that source's exclusions combined with the destination's,
    or ``None`` when they cannot be verified, in which case the source is dropped.
    """
    found = [
        _action_unit(boundary, index, checkpoint, n)
        for index, checkpoint in enumerate(boundary.lineage)
        for n in range(len(checkpoint.actions))
    ]
    if revision is not None:
        found += _revision_units(boundary, revision)
    found += _note_units(boundary)
    visible = []
    for unit in found:
        patterns = globs.get(unit.session_id)
        if unit.field not in fields or patterns is None:
            continue
        # A hidden path was stored as an opaque token: its action stays hidden too.
        if any(p.startswith("tok:") for p in unit.paths):
            continue
        if any(is_excluded(s, patterns) for s in (unit.text, unit.search_text, *unit.paths)):
            continue
        visible.append(unit)
    return _with_later_runs(visible)


def _with_later_runs(found: list[Unit]) -> list[Unit]:
    """A superseded test result says so in its own text, so it cannot be read alone."""
    latest: dict[str, Unit] = {}
    for unit in sorted((u for u in found if u.run_key), key=lambda u: u.order):
        latest.setdefault(str(unit.run_key), unit)
    out = []
    for unit in found:
        newest = latest.get(unit.run_key) if unit.run_key else None
        if newest is not None and newest.order < unit.order and newest.outcome != unit.outcome:
            later = newest.outcome or Outcome.UNKNOWN.value
            unit = replace(
                unit, text=f"{unit.text} (a later recorded run of this command: {later})"
            )
        out.append(unit)
    return out


__all__ = [
    "MAX_SCAN_BYTES",
    "MAX_SCAN_RECORDS",
    "Boundary",
    "Citation",
    "NoteRecord",
    "Revision",
    "RevisionHead",
    "Scan",
    "Unit",
    "coverage",
    "find_handoff",
    "load_boundary",
    "load_revision",
    "observation",
    "revision_head",
    "units",
]
