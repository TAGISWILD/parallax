"""Understanding stores (roadmap v6 · R1): in-memory reference and SQLite.

Both wrap a ledger store and commit under its lock / write transaction, so the
holder, generation and request checks serialise with ``take_over`` and with
checkpoint commits. Semantics are pinned in ``parallax.contracts.understanding`` and
by ``tests/parallax/contract/test_understanding_contract.py``.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import replace
from typing import Protocol

from parallax.contracts import clock, ids
from parallax.contracts.records import (
    CLOSED_TASK_STATES,
    Checkpoint,
    Coverage,
    Session,
    Task,
)
from parallax.contracts.store import (
    ConflictError,
    InMemoryLedgerStore,
    InvalidRecordError,
    NotFoundError,
)
from parallax.contracts.understanding import (
    WITHDRAWN_CONTENT,
    SaveResult,
    StaleReason,
    StaleUnderstandingError,
    Understanding,
    UnderstandingDraft,
    content_digest,
    decode_content,
    encode_content,
    validate_content,
)
from parallax.store.sqlite import SqliteLedgerStore


class UnderstandingStore(Protocol):
    def save(self, draft: UnderstandingDraft) -> SaveResult:
        """Append the next revision atomically, or raise ``StaleUnderstandingError``."""
        ...

    def latest(self, task_id: str) -> Understanding | None: ...

    def history(self, task_id: str) -> list[Understanding]: ...

    def get(self, understanding_id: str) -> Understanding: ...

    def withdraw(self, understanding_id: str) -> Understanding:
        """Remove the content, keep the payload-free row. Idempotent."""
        ...


def _carrier(draft: UnderstandingDraft) -> Checkpoint:
    # Payload-free: the understanding row holds the content; the checkpoint carries
    # ownership. Coverage is lowered to the session's by the ledger.
    return Checkpoint(
        checkpoint_id="",
        session_id=draft.session_id,
        seq=0,
        source_first=None,
        source_last=None,
        request_seq=draft.request_seq,
        plan=None,
        actions=(),
        coverage=Coverage.UNKNOWN,
        observation_id=None,
        committed_at="",
    )


def _check_draft(draft: UnderstandingDraft) -> None:
    validate_content(draft.content)
    if draft.understanding_id is not None and not ids.is_id(draft.understanding_id):
        raise InvalidRecordError("understanding_id must be a Parallax ID")
    if draft.expected_generation < 0 or draft.request_seq < 1:
        raise InvalidRecordError("expected_generation and request_seq must be valid")
    if any(not isinstance(p, str) for p in draft.withheld):
        raise InvalidRecordError("withheld must be field paths")


def _stale_check(
    draft: UnderstandingDraft,
    session: Session | None,
    task: Task,
    latest_id: str | None,
    request_count: int,
) -> StaleReason | None:
    if session is None or session.task_id != task.task_id:
        return "not_member"
    if task.state in CLOSED_TASK_STATES:
        return "task_closed"
    if task.holder_session_id != session.session_id:
        return "not_holder"
    if task.holder_generation != draft.expected_generation:
        return "generation_changed"
    if latest_id != draft.expected_parent_id:
        return "parent_changed"
    if draft.request_seq != request_count:
        return "request_changed"
    return None


def _same_retry(existing: Understanding, draft: UnderstandingDraft, digest: str) -> bool:
    return (
        existing.session_id == draft.session_id
        and existing.content_digest == digest
        and existing.withdrawn_at is None
    )


# ------------------------------------------------------------------ in memory


class InMemoryUnderstandingStore:
    def __init__(self, ledger: InMemoryLedgerStore) -> None:
        self.ledger = ledger
        self._by_task: dict[str, list[Understanding]] = {}
        self._by_id: dict[str, Understanding] = {}

    def save(self, draft: UnderstandingDraft) -> SaveResult:
        _check_draft(draft)
        digest = content_digest(draft.content)
        with self.ledger._lock:
            session = self.ledger._sessions.get(draft.session_id)
            if session is None:
                raise NotFoundError(f"unknown session {draft.session_id}")
            if draft.understanding_id in self._by_id:
                existing = self._by_id[draft.understanding_id]
                if _same_retry(existing, draft, digest):
                    return SaveResult(existing, duplicate=True)
                raise ConflictError(f"understanding {draft.understanding_id} is immutable")
            task = self.ledger._get_task(session.task_id)
            chain = self._by_task.setdefault(task.task_id, [])
            latest_id = chain[-1].understanding_id if chain else None
            request_count = len(self.ledger._requests[task.task_id])
            reason = _stale_check(draft, session, task, latest_id, request_count)
            if reason is not None:
                raise StaleUnderstandingError(
                    reason,
                    current_parent_id=latest_id,
                    current_generation=task.holder_generation,
                    current_request_seq=request_count,
                    holder_session_id=task.holder_session_id,
                )
            carrier = self.ledger.commit_checkpoint(_carrier(draft))  # same RLock
            record = Understanding(
                understanding_id=draft.understanding_id or ids.new_id(),
                task_id=task.task_id,
                revision_no=len(chain) + 1,
                parent_id=latest_id,
                session_id=session.session_id,
                author=session.adapter,
                checkpoint_id=carrier.checkpoint_id,
                request_seq=draft.request_seq,
                holder_generation_at_commit=task.holder_generation,
                worktree_id=session.worktree_id,
                observed_branch=draft.observed_branch,
                observed_head=draft.observed_head,
                content=draft.content,
                withheld=tuple(draft.withheld),
                content_digest=digest,
                created_at=carrier.committed_at,
            )
            chain.append(record)
            self._by_id[record.understanding_id] = record
            return SaveResult(record)

    def latest(self, task_id: str) -> Understanding | None:
        with self.ledger._lock:
            self.ledger._get_task(task_id)
            chain = self._by_task.get(task_id, [])
            return chain[-1] if chain else None

    def history(self, task_id: str) -> list[Understanding]:
        with self.ledger._lock:
            self.ledger._get_task(task_id)
            return list(self._by_task.get(task_id, []))

    def get(self, understanding_id: str) -> Understanding:
        with self.ledger._lock:
            try:
                return self._by_id[understanding_id]
            except KeyError:
                raise NotFoundError(f"unknown understanding {understanding_id}") from None

    def withdraw(self, understanding_id: str) -> Understanding:
        with self.ledger._lock:
            record = self.get(understanding_id)
            if record.withdrawn_at is not None:
                return record
            withdrawn = replace(record, content=WITHDRAWN_CONTENT, withdrawn_at=clock.now())
            chain = self._by_task[record.task_id]
            chain[record.revision_no - 1] = withdrawn
            self._by_id[understanding_id] = withdrawn
            return withdrawn


# --------------------------------------------------------------------- SQLite

_COLS = (
    "understanding_id, task_id, revision_no, parent_id, session_id, author, checkpoint_id, "
    "request_seq, holder_generation_at_commit, worktree_id, observed_branch, observed_head, "
    "content_json, withheld_json, content_digest, created_at, withdrawn_at"
)


def _row(row: sqlite3.Row | tuple[object, ...]) -> Understanding:
    (
        understanding_id,
        task_id,
        revision_no,
        parent_id,
        session_id,
        author,
        checkpoint_id,
        request_seq,
        generation,
        worktree_id,
        branch,
        head,
        content_json,
        withheld_json,
        digest,
        created_at,
        withdrawn_at,
    ) = tuple(row)
    content = WITHDRAWN_CONTENT if content_json is None else decode_content(str(content_json))
    withheld = json.loads(str(withheld_json))
    return Understanding(
        understanding_id=str(understanding_id),
        task_id=str(task_id),
        revision_no=int(str(revision_no)),
        parent_id=None if parent_id is None else str(parent_id),
        session_id=str(session_id),
        author=str(author),
        checkpoint_id=str(checkpoint_id),
        request_seq=int(str(request_seq)),
        holder_generation_at_commit=int(str(generation)),
        worktree_id=str(worktree_id),
        observed_branch=None if branch is None else str(branch),
        observed_head=None if head is None else str(head),
        content=content,
        withheld=tuple(str(p) for p in withheld),
        content_digest=str(digest),
        created_at=str(created_at),
        withdrawn_at=None if withdrawn_at is None else str(withdrawn_at),
    )


class SqliteUnderstandingStore:
    """Shares ``ledger.db`` and its write transaction (schema ``006_understanding.sql``)."""

    def __init__(self, ledger: SqliteLedgerStore) -> None:
        self.ledger = ledger

    def save(self, draft: UnderstandingDraft) -> SaveResult:
        _check_draft(draft)
        digest = content_digest(draft.content)
        content_json = encode_content(draft.content)
        with self.ledger.write_transaction() as conn:
            session = self.ledger._get_session(conn, draft.session_id)
            if draft.understanding_id is not None:
                found = conn.execute(
                    f"SELECT {_COLS} FROM understanding_revision WHERE understanding_id = ?",
                    (draft.understanding_id,),
                ).fetchone()
                if found is not None:
                    existing = _row(found)
                    if _same_retry(existing, draft, digest):
                        return SaveResult(existing, duplicate=True)
                    raise ConflictError(f"understanding {draft.understanding_id} is immutable")
            task = self.ledger._get_task(conn, session.task_id)
            latest = conn.execute(
                "SELECT understanding_id, revision_no FROM understanding_revision "
                "WHERE task_id = ? ORDER BY revision_no DESC LIMIT 1",
                (task.task_id,),
            ).fetchone()
            latest_id = None if latest is None else str(latest[0])
            revision_no = 1 if latest is None else int(latest[1]) + 1
            request_count = int(
                conn.execute(
                    "SELECT COUNT(*) FROM request_update WHERE task_id = ?", (task.task_id,)
                ).fetchone()[0]
            )
            reason = _stale_check(draft, session, task, latest_id, request_count)
            if reason is not None:
                raise StaleUnderstandingError(
                    reason,
                    current_parent_id=latest_id,
                    current_generation=task.holder_generation,
                    current_request_seq=request_count,
                    holder_session_id=task.holder_session_id,
                )
            carrier = self.ledger.commit_checkpoint_in(conn, _carrier(draft))
            record = Understanding(
                understanding_id=draft.understanding_id or ids.new_id(),
                task_id=task.task_id,
                revision_no=revision_no,
                parent_id=latest_id,
                session_id=session.session_id,
                author=session.adapter,
                checkpoint_id=carrier.checkpoint_id,
                request_seq=draft.request_seq,
                holder_generation_at_commit=task.holder_generation,
                worktree_id=session.worktree_id,
                observed_branch=draft.observed_branch,
                observed_head=draft.observed_head,
                content=draft.content,
                withheld=tuple(draft.withheld),
                content_digest=digest,
                created_at=carrier.committed_at,
            )
            conn.execute(
                f"INSERT INTO understanding_revision ({_COLS}) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)",
                (
                    record.understanding_id,
                    record.task_id,
                    record.revision_no,
                    record.parent_id,
                    record.session_id,
                    record.author,
                    record.checkpoint_id,
                    record.request_seq,
                    record.holder_generation_at_commit,
                    record.worktree_id,
                    record.observed_branch,
                    record.observed_head,
                    content_json,
                    json.dumps(list(record.withheld)),
                    record.content_digest,
                    record.created_at,
                ),
            )
            return SaveResult(record)

    def _task_exists(self, conn: sqlite3.Connection, task_id: str) -> None:
        self.ledger._get_task(conn, task_id)

    def latest(self, task_id: str) -> Understanding | None:
        with self.ledger.read_connection() as conn:
            self._task_exists(conn, task_id)
            row = conn.execute(
                f"SELECT {_COLS} FROM understanding_revision WHERE task_id = ? "
                "ORDER BY revision_no DESC LIMIT 1",
                (task_id,),
            ).fetchone()
            return None if row is None else _row(row)

    def history(self, task_id: str) -> list[Understanding]:
        with self.ledger.read_connection() as conn:
            self._task_exists(conn, task_id)
            rows = conn.execute(
                f"SELECT {_COLS} FROM understanding_revision WHERE task_id = ? "
                "ORDER BY revision_no",
                (task_id,),
            ).fetchall()
            return [_row(r) for r in rows]

    def get(self, understanding_id: str) -> Understanding:
        with self.ledger.read_connection() as conn:
            row = conn.execute(
                f"SELECT {_COLS} FROM understanding_revision WHERE understanding_id = ?",
                (understanding_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"unknown understanding {understanding_id}")
            return _row(row)

    def withdraw(self, understanding_id: str) -> Understanding:
        with self.ledger.write_transaction() as conn:
            row = conn.execute(
                f"SELECT {_COLS} FROM understanding_revision WHERE understanding_id = ?",
                (understanding_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"unknown understanding {understanding_id}")
            record = _row(row)
            if record.withdrawn_at is not None:
                return record
            now = clock.now()
            conn.execute(
                "UPDATE understanding_revision SET content_json = NULL, withdrawn_at = ? "
                "WHERE understanding_id = ?",
                (now, understanding_id),
            )
            return replace(record, content=WITHDRAWN_CONTENT, withdrawn_at=now)
