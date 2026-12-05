"""``LedgerStore`` protocol and the in-memory reference store (01-contracts §3.1).

``InMemoryLedgerStore`` is both the fake that P2 builds against and the semantic
reference for P1's SQLite store. Both must pass ``tests/parallax/contract``.

Semantics pinned here (v5 §4 resume transaction, §11 ``A ·`` fixtures):

* ``take_over`` succeeds only when the selected checkpoint belongs to the source
  session, both sessions belong to the task, the holder generation equals the
  expected one, the source tip equals the expected one and the current task
  checkpoint equals the expected pointer. Otherwise nothing
  changes and the current tip and generation come back.
* ``take_over`` and ``commit_checkpoint`` are serialised.
* After a takeover the old session can still commit checkpoints (history survives),
  but they never move ``current_checkpoint_id`` or the holder.
* ``ingest`` deduplicates by ``(session, source_event_id)`` or
  ``(session, source_offset)``. Events with neither are stored every time, and such
  a session can never report ``CONTIGUOUS`` coverage.
* A checkpoint never claims better coverage than its session has.
* Checkpoints record task holder/generation under the same lock as their append;
  draft-supplied ownership is never trusted.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Literal, NamedTuple, Protocol

from parallax.contracts import clock, ids
from parallax.contracts.digest import text_digest
from parallax.contracts.records import (
    CLOSED_TASK_STATES,
    OPEN_TASK_STATES,
    Attempt,
    AttemptReason,
    CapturedEvent,
    CaptureGap,
    Checkpoint,
    Coverage,
    Handoff,
    RepoRegistration,
    RequestKind,
    RequestUpdate,
    Session,
    TakeoverRequest,
    Task,
    TaskState,
    Worktree,
    WorktreeObservation,
)

# ------------------------------------------------------------------------- errors


class StoreError(Exception):
    """Base class for store failures."""


class NotFoundError(StoreError, LookupError):
    """A referenced record does not exist."""


class ConflictError(StoreError):
    """The write conflicts with an existing record (duplicate ID, identity clash)."""


class InvalidRecordError(StoreError, ValueError):
    """The record is malformed or inconsistent with what the store holds."""


class TaskClosedError(StoreError):
    """The task is completed or abandoned and cannot accept this change."""


class IncompatibleStoreError(StoreError):
    """The store was written by a newer contract version; this client must not write."""


# ----------------------------------------------------------------------- protocol

TakeoverReason = Literal[
    "ok",
    "tip_advanced",
    "generation_changed",
    "current_checkpoint_changed",
    "not_member",
    "task_closed",
]


class TakeoverResult(NamedTuple):
    ok: bool
    handoff: Handoff | None
    reason: TakeoverReason
    current_tip: str | None
    current_generation: int


_COVERAGE_RANK = {Coverage.CONTIGUOUS: 0, Coverage.UNKNOWN: 1, Coverage.KNOWN_LOSS: 2}


def weakest_coverage(*values: Coverage) -> Coverage:
    """The least complete of several coverage values (KNOWN_LOSS > UNKNOWN > CONTIGUOUS)."""
    return max(values, key=_COVERAGE_RANK.__getitem__)


class LedgerStore(Protocol):
    # identity
    def register_repo(self, git_common_dir: str, display_name: str) -> RepoRegistration:
        """Idempotent per ``git_common_dir``: linked worktrees map to one repo."""
        ...

    def register_worktree(self, repo_id: str, path: str, shared_mode: bool) -> Worktree: ...

    def start_task(self, repo_id: str, goal: str) -> tuple[Task, Attempt]:
        """Creates the task, attempt 1 (``INITIAL``) and request 1 (``INITIAL``, the goal)."""
        ...

    def append_request(self, task_id: str, kind: RequestKind, text: str | None) -> RequestUpdate:
        """Appends to the ordered request history. Never creates an attempt (D4)."""
        ...

    def new_attempt(self, task_id: str, reason: AttemptReason) -> Attempt: ...

    def open_session(
        self,
        task_id: str,
        adapter: str,
        adapter_version: str,
        adapter_session_ref: str | None,
        worktree_id: str,
        observed_branch: str | None,
        observed_head: str | None,
    ) -> Session:
        """Opens a session on the task's latest attempt. Reuses the session with the
        same ``(adapter, adapter_session_ref)`` on the same task. The first session
        of a task with no holder becomes the holder without changing the generation."""
        ...

    def set_task_state(self, task_id: str, state: TaskState) -> Task:
        """ACTIVE and INTERRUPTED switch freely; COMPLETED and ABANDONED are final."""
        ...

    # capture (must be fast: called from hooks inside a time bound)
    def ingest(self, event: CapturedEvent) -> Literal["stored", "duplicate"]: ...

    def record_gap(self, gap: CaptureGap) -> None: ...

    def save_observation(self, obs: WorktreeObservation) -> None: ...

    def commit_checkpoint(self, draft: Checkpoint) -> Checkpoint:
        """Assigns sequence, time, ownership and optional ID; lowers coverage to
        the session's. Ownership is read inside the transaction with take_over."""
        ...

    # reads
    def repo(self, repo_id: str) -> RepoRegistration: ...

    def worktree(self, worktree_id: str) -> Worktree: ...

    def task(self, task_id: str) -> Task: ...

    def tasks(self, repo_id: str, states: Iterable[TaskState] = ...) -> list[Task]:
        """Tasks in creation order; defaults to open tasks (ACTIVE, INTERRUPTED)."""
        ...

    def requests(self, task_id: str) -> list[RequestUpdate]: ...

    def attempts(self, task_id: str) -> list[Attempt]: ...

    def session(self, session_id: str) -> Session: ...

    def find_session(self, adapter: str, adapter_session_ref: str) -> Session | None: ...

    def sessions(self, task_id: str) -> list[Session]: ...

    def events(self, session_id: str) -> list[CapturedEvent]: ...

    def gaps(self, session_id: str) -> list[CaptureGap]: ...

    def checkpoints(self, session_id: str, after_seq: int = 0) -> list[Checkpoint]: ...

    def observation(self, observation_id: str) -> WorktreeObservation: ...

    def coverage(self, session_id: str) -> tuple[Coverage, str | None, str | None]:
        """(coverage, last_event_at, last_checkpoint_at)"""
        ...

    def handoffs(self, task_id: str) -> list[Handoff]: ...

    # handoff (atomic with respect to commit_checkpoint)
    def take_over(self, req: TakeoverRequest) -> TakeoverResult: ...


# --------------------------------------------------------------- in-memory store


@dataclass
class _CaptureState:
    events: list[CapturedEvent] = field(default_factory=list)
    seen_ids: set[str] = field(default_factory=set)
    seen_offsets: set[int] = field(default_factory=set)
    unidentified: bool = False
    gaps: list[CaptureGap] = field(default_factory=list)
    last_source_ref: str | None = None
    last_event_at: str | None = None
    last_checkpoint_at: str | None = None

    def coverage(self) -> Coverage:
        if self.gaps:
            return Coverage.KNOWN_LOSS
        if not self.events or self.unidentified:
            return Coverage.UNKNOWN
        return Coverage.CONTIGUOUS


class InMemoryLedgerStore:
    """Thread-safe reference implementation of :class:`LedgerStore`."""

    def __init__(self, store_id: str | None = None) -> None:
        self.store_id = store_id or ids.new_id()
        self._lock = threading.RLock()
        self._repos: dict[str, RepoRegistration] = {}
        self._repo_by_common_dir: dict[str, str] = {}
        self._worktrees: dict[str, Worktree] = {}
        self._tasks: dict[str, Task] = {}
        self._requests: dict[str, list[RequestUpdate]] = {}
        self._attempts: dict[str, list[Attempt]] = {}
        self._sessions: dict[str, Session] = {}
        self._session_by_ref: dict[tuple[str, str], str] = {}
        self._capture: dict[str, _CaptureState] = {}
        self._observations: dict[str, WorktreeObservation] = {}
        self._checkpoints: dict[str, list[Checkpoint]] = {}
        self._checkpoint_ids: dict[str, Checkpoint] = {}
        self._handoffs: dict[str, list[Handoff]] = {}

    # ------------------------------------------------------------------ helpers

    def _get_task(self, task_id: str) -> Task:
        try:
            return self._tasks[task_id]
        except KeyError:
            raise NotFoundError(f"unknown task {task_id}") from None

    def _open_task(self, task_id: str) -> Task:
        task = self._get_task(task_id)
        if task.state in CLOSED_TASK_STATES:
            raise TaskClosedError(f"task {task_id} is {task.state.value}")
        return task

    def _get_session(self, session_id: str) -> Session:
        try:
            return self._sessions[session_id]
        except KeyError:
            raise NotFoundError(f"unknown session {session_id}") from None

    def _tip(self, session_id: str) -> str | None:
        chain = self._checkpoints.get(session_id, [])
        return chain[-1].checkpoint_id if chain else None

    # ----------------------------------------------------------------- identity

    def register_repo(self, git_common_dir: str, display_name: str) -> RepoRegistration:
        if not git_common_dir:
            raise InvalidRecordError("git_common_dir is required")
        with self._lock:
            existing = self._repo_by_common_dir.get(git_common_dir)
            if existing is not None:
                return self._repos[existing]
            repo = RepoRegistration(
                repo_id=ids.new_id(),
                store_id=self.store_id,
                git_common_dir=git_common_dir,
                display_name=display_name,
                team_repo_id=None,
                registered_at=clock.now(),
            )
            self._repos[repo.repo_id] = repo
            self._repo_by_common_dir[git_common_dir] = repo.repo_id
            return repo

    def register_worktree(self, repo_id: str, path: str, shared_mode: bool) -> Worktree:
        if not path:
            raise InvalidRecordError("worktree path is required")
        with self._lock:
            self.repo(repo_id)
            wt = Worktree(
                worktree_id=ids.new_id(),
                repo_id=repo_id,
                last_seen_path=path,
                shared_mode=shared_mode,
                registered_at=clock.now(),
            )
            self._worktrees[wt.worktree_id] = wt
            return wt

    def start_task(self, repo_id: str, goal: str) -> tuple[Task, Attempt]:
        if not goal.strip():
            raise InvalidRecordError("a task needs a non-empty goal")
        with self._lock:
            self.repo(repo_id)
            created = clock.now()
            task = Task(
                task_id=ids.new_id(),
                store_id=self.store_id,
                repo_id=repo_id,
                initial_goal=goal,
                state=TaskState.ACTIVE,
                holder_generation=0,
                holder_session_id=None,
                current_checkpoint_id=None,
                parent_task_id=None,
                created_at=created,
            )
            attempt = Attempt(ids.new_id(), task.task_id, 1, AttemptReason.INITIAL, created)
            request = RequestUpdate(
                task.task_id, 1, RequestKind.INITIAL, goal, text_digest(goal), created
            )
            self._tasks[task.task_id] = task
            self._attempts[task.task_id] = [attempt]
            self._requests[task.task_id] = [request]
            self._handoffs[task.task_id] = []
            return task, attempt

    def append_request(self, task_id: str, kind: RequestKind, text: str | None) -> RequestUpdate:
        if kind is RequestKind.INITIAL:
            raise InvalidRecordError("only start_task records the initial request")
        with self._lock:
            self._open_task(task_id)
            history = self._requests[task_id]
            update = RequestUpdate(
                task_id, len(history) + 1, kind, text, text_digest(text), clock.now()
            )
            history.append(update)
            return update

    def new_attempt(self, task_id: str, reason: AttemptReason) -> Attempt:
        if reason is AttemptReason.INITIAL:
            raise InvalidRecordError("only start_task creates the initial attempt")
        with self._lock:
            self._open_task(task_id)
            chain = self._attempts[task_id]
            attempt = Attempt(ids.new_id(), task_id, len(chain) + 1, reason, clock.now())
            chain.append(attempt)
            return attempt

    def open_session(
        self,
        task_id: str,
        adapter: str,
        adapter_version: str,
        adapter_session_ref: str | None,
        worktree_id: str,
        observed_branch: str | None,
        observed_head: str | None,
    ) -> Session:
        if not adapter or not adapter_version:
            raise InvalidRecordError("adapter and adapter_version are required")
        with self._lock:
            task = self._open_task(task_id)
            wt = self.worktree(worktree_id)
            if wt.repo_id != task.repo_id:
                raise InvalidRecordError("worktree belongs to a different repository")
            if adapter_session_ref is not None:
                existing_id = self._session_by_ref.get((adapter, adapter_session_ref))
                if existing_id is not None:
                    existing = self._sessions[existing_id]
                    if existing.task_id != task_id:
                        raise ConflictError(
                            f"{adapter} session {adapter_session_ref} belongs to another task"
                        )
                    return existing
            session = Session(
                session_id=ids.new_id(),
                task_id=task_id,
                attempt_id=self._attempts[task_id][-1].attempt_id,
                adapter=adapter,
                adapter_version=adapter_version,
                adapter_session_ref=adapter_session_ref,
                worktree_id=worktree_id,
                observed_branch=observed_branch,
                observed_head=observed_head,
                started_at=clock.now(),
            )
            self._sessions[session.session_id] = session
            if adapter_session_ref is not None:
                self._session_by_ref[(adapter, adapter_session_ref)] = session.session_id
            self._capture[session.session_id] = _CaptureState()
            self._checkpoints[session.session_id] = []
            if task.holder_session_id is None:
                self._tasks[task_id] = replace(task, holder_session_id=session.session_id)
            return session

    def set_task_state(self, task_id: str, state: TaskState) -> Task:
        with self._lock:
            task = self._get_task(task_id)
            if task.state is state:
                return task
            if task.state in CLOSED_TASK_STATES:
                raise TaskClosedError(f"task {task_id} is {task.state.value}")
            updated = replace(task, state=state)
            self._tasks[task_id] = updated
            return updated

    # ------------------------------------------------------------------ capture

    def ingest(self, event: CapturedEvent) -> Literal["stored", "duplicate"]:
        with self._lock:
            self._get_session(event.session_id)
            state = self._capture[event.session_id]
            if event.source_event_id is not None and event.source_event_id in state.seen_ids:
                return "duplicate"
            if event.source_offset is not None and event.source_offset in state.seen_offsets:
                return "duplicate"
            state.events.append(event)
            if event.source_event_id is not None:
                state.seen_ids.add(event.source_event_id)
                state.last_source_ref = event.source_event_id
            if event.source_offset is not None:
                state.seen_offsets.add(event.source_offset)
                if event.source_event_id is None:
                    state.last_source_ref = str(event.source_offset)
            if not event.has_source_identity:
                state.unidentified = True
            if state.last_event_at is None or event.observed_at > state.last_event_at:
                state.last_event_at = event.observed_at
            return "stored"

    def record_gap(self, gap: CaptureGap) -> None:
        with self._lock:
            self._get_session(gap.session_id)
            state = self._capture[gap.session_id]
            if any(g.gap_id == gap.gap_id for g in state.gaps):
                raise ConflictError(f"gap {gap.gap_id} already recorded")
            state.gaps.append(gap)

    def save_observation(self, obs: WorktreeObservation) -> None:
        with self._lock:
            self.worktree(obs.worktree_id)
            if obs.observation_id in self._observations:
                raise ConflictError(f"observation {obs.observation_id} is immutable")
            if obs.omitted_count < 0:
                raise InvalidRecordError("omitted_count cannot be negative")
            self._observations[obs.observation_id] = obs

    def commit_checkpoint(self, draft: Checkpoint) -> Checkpoint:
        with self._lock:
            session = self._get_session(draft.session_id)
            checkpoint_id = draft.checkpoint_id or ids.new_id()
            if checkpoint_id in self._checkpoint_ids:
                raise ConflictError(f"checkpoint {checkpoint_id} is immutable")
            if draft.observation_id is not None:
                obs = self.observation(draft.observation_id)
                if obs.worktree_id != session.worktree_id:
                    raise InvalidRecordError("observation is of a different worktree")
            request_count = len(self._requests[session.task_id])
            if not 1 <= draft.request_seq <= request_count:
                raise InvalidRecordError(
                    f"request_seq {draft.request_seq} outside 1..{request_count}"
                )
            state = self._capture[session.session_id]
            chain = self._checkpoints[session.session_id]
            task = self._tasks[session.task_id]
            committed = replace(
                draft,
                checkpoint_id=checkpoint_id,
                seq=len(chain) + 1,
                coverage=weakest_coverage(draft.coverage, state.coverage()),
                committed_at=clock.now(),
                holder_generation_at_commit=task.holder_generation,
                holder_session_id_at_commit=task.holder_session_id,
            )
            chain.append(committed)
            self._checkpoint_ids[checkpoint_id] = committed
            state.last_checkpoint_at = committed.committed_at
            if task.holder_session_id == session.session_id and task.state in OPEN_TASK_STATES:
                self._tasks[task.task_id] = replace(task, current_checkpoint_id=checkpoint_id)
            return committed

    # -------------------------------------------------------------------- reads

    def repo(self, repo_id: str) -> RepoRegistration:
        with self._lock:
            try:
                return self._repos[repo_id]
            except KeyError:
                raise NotFoundError(f"unknown repo {repo_id}") from None

    def worktree(self, worktree_id: str) -> Worktree:
        with self._lock:
            try:
                return self._worktrees[worktree_id]
            except KeyError:
                raise NotFoundError(f"unknown worktree {worktree_id}") from None

    def task(self, task_id: str) -> Task:
        with self._lock:
            return self._get_task(task_id)

    def tasks(self, repo_id: str, states: Iterable[TaskState] = OPEN_TASK_STATES) -> list[Task]:
        wanted = frozenset(states)
        with self._lock:
            self.repo(repo_id)
            found = [t for t in self._tasks.values() if t.repo_id == repo_id and t.state in wanted]
        return sorted(found, key=lambda t: (t.created_at, t.task_id))

    def requests(self, task_id: str) -> list[RequestUpdate]:
        with self._lock:
            self._get_task(task_id)
            return list(self._requests[task_id])

    def attempts(self, task_id: str) -> list[Attempt]:
        with self._lock:
            self._get_task(task_id)
            return list(self._attempts[task_id])

    def session(self, session_id: str) -> Session:
        with self._lock:
            return self._get_session(session_id)

    def find_session(self, adapter: str, adapter_session_ref: str) -> Session | None:
        with self._lock:
            session_id = self._session_by_ref.get((adapter, adapter_session_ref))
            return None if session_id is None else self._sessions[session_id]

    def sessions(self, task_id: str) -> list[Session]:
        with self._lock:
            self._get_task(task_id)
            found = [s for s in self._sessions.values() if s.task_id == task_id]
        return sorted(found, key=lambda s: (s.started_at, s.session_id))

    def events(self, session_id: str) -> list[CapturedEvent]:
        with self._lock:
            self._get_session(session_id)
            return list(self._capture[session_id].events)

    def gaps(self, session_id: str) -> list[CaptureGap]:
        with self._lock:
            self._get_session(session_id)
            return list(self._capture[session_id].gaps)

    def checkpoints(self, session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        with self._lock:
            self._get_session(session_id)
            return [c for c in self._checkpoints[session_id] if c.seq > after_seq]

    def observation(self, observation_id: str) -> WorktreeObservation:
        with self._lock:
            try:
                return self._observations[observation_id]
            except KeyError:
                raise NotFoundError(f"unknown observation {observation_id}") from None

    def coverage(self, session_id: str) -> tuple[Coverage, str | None, str | None]:
        with self._lock:
            self._get_session(session_id)
            state = self._capture[session_id]
            return state.coverage(), state.last_event_at, state.last_checkpoint_at

    def handoffs(self, task_id: str) -> list[Handoff]:
        with self._lock:
            self._get_task(task_id)
            return list(self._handoffs[task_id])

    # ------------------------------------------------------------------ handoff

    def take_over(self, req: TakeoverRequest) -> TakeoverResult:
        with self._lock:
            task = self._get_task(req.task_id)
            source = self._sessions.get(req.source_session_id)
            tip = self._tip(req.source_session_id) if source is not None else None

            def fail(reason: TakeoverReason) -> TakeoverResult:
                return TakeoverResult(False, None, reason, tip, task.holder_generation)

            if task.state in CLOSED_TASK_STATES:
                return fail("task_closed")
            successor = self._sessions.get(req.successor_session_id)
            selected = self._checkpoint_ids.get(req.selected_checkpoint_id)
            if (
                source is None
                or successor is None
                or selected is None
                or source.task_id != task.task_id
                or successor.task_id != task.task_id
                or selected.session_id != source.session_id
                or source.session_id == successor.session_id
            ):
                return fail("not_member")
            if task.holder_generation != req.expected_generation:
                return fail("generation_changed")
            if tip != req.expected_source_tip:
                return fail("tip_advanced")
            if task.current_checkpoint_id != req.expected_current_checkpoint_id:
                return fail("current_checkpoint_changed")

            resulting = task.holder_generation + 1
            handoff = Handoff(
                handoff_id=ids.new_id(),
                task_id=task.task_id,
                source_session_id=source.session_id,
                selected_checkpoint_id=selected.checkpoint_id,
                expected_source_tip=req.expected_source_tip,
                expected_generation=req.expected_generation,
                successor_session_id=successor.session_id,
                resulting_generation=resulting,
                committed_at=clock.now(),
            )
            if any(h.resulting_generation == resulting for h in self._handoffs[task.task_id]):
                return fail("generation_changed")  # backstop, mirrors the SQL UNIQUE
            self._handoffs[task.task_id].append(handoff)
            self._tasks[task.task_id] = replace(
                task,
                state=TaskState.ACTIVE,
                holder_generation=resulting,
                holder_session_id=successor.session_id,
                current_checkpoint_id=selected.checkpoint_id,
            )
            return TakeoverResult(True, handoff, "ok", tip, resulting)
