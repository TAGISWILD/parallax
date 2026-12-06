"""``SqliteLedgerStore``: the durable ``LedgerStore`` (P1 S01 to S03).

Semantics match ``parallax.contracts.store.InMemoryLedgerStore`` exactly; both run
the shared contract suite. Every write is one short ``BEGIN IMMEDIATE`` transaction
that touches only SQLite, so ``commit_checkpoint`` and ``take_over`` serialise
across threads *and* processes (v5 §4 resume step 2). Each transaction re-checks the
store's contract version, so an old client that opened the store before an upgrade
stops writing (v5 §9).
"""

from __future__ import annotations

import sqlite3
import sys
import threading
from collections.abc import Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager
from pathlib import Path
from types import TracebackType
from typing import Any, Literal

from parallax.contracts import CONTRACT_VERSION, clock, ids
from parallax.contracts.digest import text_digest
from parallax.contracts.records import (
    CLOSED_TASK_STATES,
    OPEN_TASK_STATES,
    Area,
    Attempt,
    AttemptReason,
    CapturedEvent,
    CaptureGap,
    Checkpoint,
    Coverage,
    EntryStatus,
    EventKind,
    FsStability,
    Handoff,
    ObservedEntry,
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
from parallax.contracts.store import (
    ConflictError,
    InvalidRecordError,
    NotFoundError,
    TakeoverReason,
    TakeoverResult,
    TaskClosedError,
    weakest_coverage,
)
from parallax.store import codec
from parallax.store.connect import connect
from parallax.store.errors import (
    CorruptStoreError,
    IncompatibleStoreError,
    StoreBusyError,
    StoreError,
    StoreFullError,
)
from parallax.store.limits import DB_FILENAME, MIGRATION_LOCK_FILENAME, Mode
from parallax.store.migrate import check_writable, migrate, read_store_id, read_version
from parallax.store.paths import FsTypeLookup, ensure_store_root, filesystem_type

_TASK_COLS = (
    "task_id, repo_id, initial_goal, state, holder_generation, holder_session_id, "
    "current_checkpoint_id, parent_task_id, created_at"
)
_SESSION_COLS = (
    "session_id, task_id, attempt_id, adapter, adapter_version, adapter_session_ref, "
    "worktree_id, observed_branch, observed_head, started_at"
)
_CHECKPOINT_COLS_V1 = (
    "checkpoint_id, session_id, seq, source_first, source_last, request_seq, plan_json, "
    "actions_json, coverage, observation_id, committed_at"
)
# Contract v2: ownership recorded at commit time (migration 002).
_CHECKPOINT_COLS = (
    _CHECKPOINT_COLS_V1 + ", holder_generation_at_commit, holder_session_id_at_commit"
)
# A read-only client may open an unmigrated v1 store: those rows have no
# attribution, so read them as unknown (NULL) instead of failing.
_CHECKPOINT_SELECT_V1 = _CHECKPOINT_COLS_V1 + ", NULL, NULL"


def _translate(exc: sqlite3.Error) -> StoreError:
    text = str(exc).lower()
    if "full" in text:
        return StoreFullError(f"the Parallax store is full: {exc}")
    if "locked" in text or "busy" in text:
        return StoreBusyError(f"the Parallax store is busy: {exc}")
    if "malformed" in text or "not a database" in text or "corrupt" in text:
        return CorruptStoreError(f"the Parallax store is damaged: {exc}")
    return StoreError(f"store operation failed: {exc}")


class SqliteLedgerStore:
    def __init__(
        self,
        root: Path | None = None,
        *,
        mode: Mode = "cli",
        read_only: bool = False,
        fs_type: FsTypeLookup = filesystem_type,
    ) -> None:
        """Open (and create or migrate, unless ``read_only``) the store under ``root``.

        ``root`` defaults to ``PARALLAX_HOME`` or ``<prism config home>/parallax``.
        ``mode`` picks the D6 timeouts: ``"hook"`` is short, ``"cli"`` is longer.
        A store written by a newer contract version opens only with ``read_only=True``.
        """
        self.root = ensure_store_root(root, fs_type=fs_type)
        if (self.root / ".conversion-incomplete").exists():
            raise IncompatibleStoreError(
                "copy-only conversion is incomplete; preserve this directory"
            )
        self.path = self.root / DB_FILENAME
        self.mode: Mode = mode
        self.read_only = read_only
        self._lock = threading.RLock()
        try:
            self._conn: sqlite3.Connection | None = connect(self.path, mode, read_only=read_only)
        except sqlite3.DatabaseError as exc:
            raise _translate(exc) from exc
        try:
            if read_only:
                self.contract_version = read_version(self._conn)
                if self.contract_version == 0:
                    raise StoreError(f"the store at {self.path} has not been initialised")
                self.store_id = read_store_id(self._conn)
            else:
                result = migrate(self._conn, self.root / MIGRATION_LOCK_FILENAME, mode)
                self.contract_version = result.to_version
                self.store_id = result.store_id
                self._restrict_file_modes()
        except sqlite3.DatabaseError as exc:
            self.close()
            raise _translate(exc) from exc
        except BaseException:
            self.close()
            raise

    # ----------------------------------------------------------------- plumbing

    def _restrict_file_modes(self) -> None:
        if sys.platform == "win32":
            return  # inherits the profile ACL (see parallax.store.paths)
        for suffix in ("", "-wal", "-shm"):
            candidate = self.path.with_name(self.path.name + suffix)
            if candidate.exists():
                candidate.chmod(0o600)

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise StoreError("the store is closed")
        return self._conn

    def _stored_version(self, conn: sqlite3.Connection) -> int:
        row = conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'contract_version'"
        ).fetchone()
        if row is None:
            raise CorruptStoreError("schema_meta has no contract_version")
        return int(row[0])

    def ensure_writable(self) -> None:
        """Re-check before a write: another client may have upgraded the store."""
        if self.read_only:
            raise StoreError("the store was opened read-only")
        with self._lock:
            check_writable(self._stored_version(self.conn), CONTRACT_VERSION)

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        """One short write transaction; SQLite work only (never network or scans)."""
        if self.read_only:
            raise StoreError("the store was opened read-only")
        with self._lock:
            conn = self.conn
            try:
                conn.execute("BEGIN IMMEDIATE")
            except sqlite3.Error as exc:
                raise _translate(exc) from exc
            try:
                check_writable(self._stored_version(conn), CONTRACT_VERSION)
                yield conn
                conn.execute("COMMIT")
            except BaseException as exc:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                if isinstance(exc, sqlite3.IntegrityError):
                    raise ConflictError(f"store constraint violated: {exc}") from exc
                if isinstance(exc, sqlite3.Error):
                    raise _translate(exc) from exc
                raise

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            try:
                yield self.conn
            except sqlite3.Error as exc:
                raise _translate(exc) from exc

    def write_transaction(self) -> AbstractContextManager[sqlite3.Connection]:
        """Public form of the store's write transaction, for stores that share the
        database (``parallax.cards``). SQLite work only inside it."""
        return self._tx()

    def read_connection(self) -> AbstractContextManager[sqlite3.Connection]:
        return self._read()

    @contextmanager
    def read_snapshot(self) -> Iterator[sqlite3.Connection]:
        """Compose SQLite reads in one snapshot; nested readers reuse its owner."""
        with self._read() as conn:
            owns = not conn.in_transaction
            if owns:
                conn.execute("BEGIN")
            try:
                yield conn
            finally:
                if owns and conn.in_transaction:
                    conn.execute("ROLLBACK")

    def close(self) -> None:
        with self._lock:
            conn, self._conn = self._conn, None
            if conn is not None:
                conn.close()

    def __enter__(self) -> SqliteLedgerStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # ------------------------------------------------------------------ mapping

    def _task_row(self, row: tuple[Any, ...]) -> Task:
        return Task(
            task_id=str(row[0]),
            store_id=self.store_id,
            repo_id=str(row[1]),
            initial_goal=str(row[2]),
            state=TaskState(row[3]),
            holder_generation=int(row[4]),
            holder_session_id=None if row[5] is None else str(row[5]),
            current_checkpoint_id=None if row[6] is None else str(row[6]),
            parent_task_id=None if row[7] is None else str(row[7]),
            created_at=str(row[8]),
        )

    @staticmethod
    def _session_row(row: tuple[Any, ...]) -> Session:
        return Session(
            session_id=str(row[0]),
            task_id=str(row[1]),
            attempt_id=str(row[2]),
            adapter=str(row[3]),
            adapter_version=str(row[4]),
            adapter_session_ref=None if row[5] is None else str(row[5]),
            worktree_id=str(row[6]),
            observed_branch=None if row[7] is None else str(row[7]),
            observed_head=None if row[8] is None else str(row[8]),
            started_at=str(row[9]),
        )

    @staticmethod
    def _checkpoint_row(row: tuple[Any, ...]) -> Checkpoint:
        return Checkpoint(
            checkpoint_id=str(row[0]),
            session_id=str(row[1]),
            seq=int(row[2]),
            source_first=None if row[3] is None else str(row[3]),
            source_last=None if row[4] is None else str(row[4]),
            request_seq=int(row[5]),
            plan=codec.decode_plan(None if row[6] is None else str(row[6])),
            actions=codec.decode_actions(str(row[7])),
            coverage=Coverage(row[8]),
            observation_id=None if row[9] is None else str(row[9]),
            committed_at=str(row[10]),
            holder_generation_at_commit=None if row[11] is None else int(row[11]),
            holder_session_id_at_commit=None if row[12] is None else str(row[12]),
        )

    @staticmethod
    def _attempt_row(row: tuple[Any, ...]) -> Attempt:
        return Attempt(
            str(row[0]),
            str(row[1]),
            int(row[2]),
            AttemptReason(row[3]),
            str(row[4]),
        )

    @staticmethod
    def _handoff_row(row: tuple[Any, ...]) -> Handoff:
        return Handoff(
            handoff_id=str(row[0]),
            task_id=str(row[1]),
            source_session_id=str(row[2]),
            selected_checkpoint_id=str(row[3]),
            expected_source_tip=str(row[4]),
            expected_generation=int(row[5]),
            successor_session_id=str(row[6]),
            resulting_generation=int(row[7]),
            committed_at=str(row[8]),
        )

    # ------------------------------------------------------------------ lookups

    def _get_task(self, conn: sqlite3.Connection, task_id: str) -> Task:
        row = conn.execute(
            f"SELECT {_TASK_COLS} FROM task WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"unknown task {task_id}")
        return self._task_row(row)

    def _open_task(self, conn: sqlite3.Connection, task_id: str) -> Task:
        task = self._get_task(conn, task_id)
        if task.state in CLOSED_TASK_STATES:
            raise TaskClosedError(f"task {task_id} is {task.state.value}")
        return task

    def _get_session(self, conn: sqlite3.Connection, session_id: str) -> Session:
        row = conn.execute(
            f"SELECT {_SESSION_COLS} FROM session WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise NotFoundError(f"unknown session {session_id}")
        return self._session_row(row)

    @staticmethod
    def _get_repo(conn: sqlite3.Connection, repo_id: str) -> RepoRegistration:
        row = conn.execute(
            "SELECT repo_id, store_id, git_common_dir, display_name, team_repo_id, registered_at "
            "FROM repo_registration WHERE repo_id = ?",
            (repo_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"unknown repo {repo_id}")
        return RepoRegistration(*row)

    @staticmethod
    def _get_worktree(conn: sqlite3.Connection, worktree_id: str) -> Worktree:
        row = conn.execute(
            "SELECT worktree_id, repo_id, last_seen_path, shared_mode, registered_at "
            "FROM worktree WHERE worktree_id = ?",
            (worktree_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"unknown worktree {worktree_id}")
        return Worktree(row[0], row[1], row[2], bool(row[3]), row[4])

    @staticmethod
    def _tip(conn: sqlite3.Connection, session_id: str) -> str | None:
        row = conn.execute(
            "SELECT checkpoint_id FROM checkpoint WHERE session_id = ? ORDER BY seq DESC LIMIT 1",
            (session_id,),
        ).fetchone()
        return None if row is None else str(row[0])

    @staticmethod
    def _coverage_state(conn: sqlite3.Connection, session_id: str) -> Coverage:
        row = conn.execute(
            "SELECT coverage FROM session_capture_state WHERE session_id = ?", (session_id,)
        ).fetchone()
        return Coverage.UNKNOWN if row is None else Coverage(row[0])

    # ----------------------------------------------------------------- identity

    def register_repo(self, git_common_dir: str, display_name: str) -> RepoRegistration:
        if not git_common_dir:
            raise InvalidRecordError("git_common_dir is required")
        with self._tx() as conn:
            row = conn.execute(
                "SELECT repo_id FROM repo_registration WHERE git_common_dir = ?",
                (git_common_dir,),
            ).fetchone()
            if row is not None:
                return self._get_repo(conn, str(row[0]))
            repo = RepoRegistration(
                ids.new_id(), self.store_id, git_common_dir, display_name, None, clock.now()
            )
            conn.execute(
                "INSERT INTO repo_registration VALUES (?, ?, ?, ?, ?, ?)",
                (
                    repo.repo_id,
                    repo.store_id,
                    repo.git_common_dir,
                    repo.display_name,
                    None,
                    repo.registered_at,
                ),
            )
            return repo

    def register_worktree(self, repo_id: str, path: str, shared_mode: bool) -> Worktree:
        if not path:
            raise InvalidRecordError("worktree path is required")
        with self._tx() as conn:
            self._get_repo(conn, repo_id)
            wt = Worktree(ids.new_id(), repo_id, path, shared_mode, clock.now())
            conn.execute(
                "INSERT INTO worktree VALUES (?, ?, ?, ?, ?)",
                (wt.worktree_id, repo_id, path, int(shared_mode), wt.registered_at),
            )
            return wt

    def refresh_worktree(
        self, worktree_id: str, path: str, shared_mode: bool | None = None
    ) -> Worktree:
        """Record a new observed path (moved worktree) or an explicit mode change.

        SQLite-store extension used by ``capture.identity``; not part of the P0 protocol.
        """
        if not path:
            raise InvalidRecordError("worktree path is required")
        with self._tx() as conn:
            current = self._get_worktree(conn, worktree_id)
            mode = current.shared_mode if shared_mode is None else shared_mode
            conn.execute(
                "UPDATE worktree SET last_seen_path = ?, shared_mode = ? WHERE worktree_id = ?",
                (path, int(mode), worktree_id),
            )
            return Worktree(worktree_id, current.repo_id, path, mode, current.registered_at)

    def start_task(self, repo_id: str, goal: str) -> tuple[Task, Attempt]:
        if not goal.strip():
            raise InvalidRecordError("a task needs a non-empty goal")
        with self._tx() as conn:
            self._get_repo(conn, repo_id)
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
            conn.execute(
                f"INSERT INTO task ({_TASK_COLS}) VALUES (?, ?, ?, ?, 0, NULL, NULL, NULL, ?)",
                (task.task_id, repo_id, goal, task.state.value, created),
            )
            conn.execute(
                "INSERT INTO attempt VALUES (?, ?, 1, ?, ?)",
                (attempt.attempt_id, task.task_id, attempt.reason.value, created),
            )
            conn.execute(
                "INSERT INTO request_update VALUES (?, 1, ?, ?, ?, ?)",
                (task.task_id, RequestKind.INITIAL.value, goal, text_digest(goal), created),
            )
            return task, attempt

    def append_request(self, task_id: str, kind: RequestKind, text: str | None) -> RequestUpdate:
        if kind is RequestKind.INITIAL:
            raise InvalidRecordError("only start_task records the initial request")
        with self._tx() as conn:
            self._open_task(conn, task_id)
            seq = int(
                conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM request_update WHERE task_id = ?",
                    (task_id,),
                ).fetchone()[0]
            )
            update = RequestUpdate(task_id, seq, kind, text, text_digest(text), clock.now())
            conn.execute(
                "INSERT INTO request_update VALUES (?, ?, ?, ?, ?, ?)",
                (task_id, seq, kind.value, text, update.text_digest, update.recorded_at),
            )
            return update

    def new_attempt(self, task_id: str, reason: AttemptReason) -> Attempt:
        if reason is AttemptReason.INITIAL:
            raise InvalidRecordError("only start_task creates the initial attempt")
        with self._tx() as conn:
            self._open_task(conn, task_id)
            seq = int(
                conn.execute(
                    "SELECT COALESCE(MAX(seq), 0) + 1 FROM attempt WHERE task_id = ?", (task_id,)
                ).fetchone()[0]
            )
            attempt = Attempt(ids.new_id(), task_id, seq, reason, clock.now())
            conn.execute(
                "INSERT INTO attempt VALUES (?, ?, ?, ?, ?)",
                (attempt.attempt_id, task_id, seq, reason.value, attempt.started_at),
            )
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
        with self._tx() as conn:
            return self.open_session_in(
                conn,
                task_id,
                adapter,
                adapter_version,
                adapter_session_ref,
                worktree_id,
                observed_branch,
                observed_head,
            )

    def open_session_in(
        self,
        conn: sqlite3.Connection,
        task_id: str,
        adapter: str,
        adapter_version: str,
        adapter_session_ref: str | None,
        worktree_id: str,
        observed_branch: str | None,
        observed_head: str | None,
    ) -> Session:
        """Open/reuse a session inside the caller's write transaction."""
        if not adapter or not adapter_version:
            raise InvalidRecordError("adapter and adapter_version are required")
        task = self._open_task(conn, task_id)
        wt = self._get_worktree(conn, worktree_id)
        if wt.repo_id != task.repo_id:
            raise InvalidRecordError("worktree belongs to a different repository")
        if adapter_session_ref is not None:
            row = conn.execute(
                f"SELECT {_SESSION_COLS} FROM session "
                "WHERE adapter = ? AND adapter_session_ref = ?",
                (adapter, adapter_session_ref),
            ).fetchone()
            if row is not None:
                existing = self._session_row(row)
                if existing.task_id != task_id:
                    raise ConflictError(
                        f"{adapter} session {adapter_session_ref} belongs to another task"
                    )
                return existing
        attempt_id = str(
            conn.execute(
                "SELECT attempt_id FROM attempt WHERE task_id = ? ORDER BY seq DESC LIMIT 1",
                (task_id,),
            ).fetchone()[0]
        )
        session = Session(
            session_id=ids.new_id(),
            task_id=task_id,
            attempt_id=attempt_id,
            adapter=adapter,
            adapter_version=adapter_version,
            adapter_session_ref=adapter_session_ref,
            worktree_id=worktree_id,
            observed_branch=observed_branch,
            observed_head=observed_head,
            started_at=clock.now(),
        )
        conn.execute(
            f"INSERT INTO session ({_SESSION_COLS}) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                session.session_id,
                task_id,
                attempt_id,
                adapter,
                adapter_version,
                adapter_session_ref,
                worktree_id,
                observed_branch,
                observed_head,
                session.started_at,
            ),
        )
        conn.execute(
            "INSERT INTO session_capture_state (session_id, coverage) VALUES (?, 'unknown')",
            (session.session_id,),
        )
        if task.holder_session_id is None:
            conn.execute(
                "UPDATE task SET holder_session_id = ? WHERE task_id = ?",
                (session.session_id, task_id),
            )
        return session

    def set_task_state(self, task_id: str, state: TaskState) -> Task:
        with self._tx() as conn:
            task = self._get_task(conn, task_id)
            if task.state is state:
                return task
            if task.state in CLOSED_TASK_STATES:
                raise TaskClosedError(f"task {task_id} is {task.state.value}")
            conn.execute("UPDATE task SET state = ? WHERE task_id = ?", (state.value, task_id))
            return self._get_task(conn, task_id)

    # ------------------------------------------------------------------ capture

    def ingest(self, event: CapturedEvent) -> Literal["stored", "duplicate"]:
        fields_json = codec.encode_fields(event.fields)
        with self._tx() as conn:
            self._get_session(conn, event.session_id)
            if (
                event.source_event_id is not None
                and conn.execute(
                    "SELECT 1 FROM captured_event WHERE session_id = ? AND source_event_id = ?",
                    (event.session_id, event.source_event_id),
                ).fetchone()
            ):
                return "duplicate"
            if (
                event.source_offset is not None
                and conn.execute(
                    "SELECT 1 FROM captured_event WHERE session_id = ? AND source_offset = ?",
                    (event.session_id, event.source_offset),
                ).fetchone()
            ):
                return "duplicate"
            previous = int(
                conn.execute(
                    "SELECT COALESCE(MAX(local_seq), 0) FROM captured_event WHERE session_id = ?",
                    (event.session_id,),
                ).fetchone()[0]
            )
            conn.execute(
                "INSERT INTO captured_event VALUES (?, ?, ?, ?, ?, ?, ?)",
                (
                    event.session_id,
                    previous + 1,
                    event.kind.value,
                    event.source_event_id,
                    event.source_offset,
                    event.observed_at,
                    fields_json,
                ),
            )
            state = conn.execute(
                "SELECT coverage, last_event_at, last_source_ref FROM session_capture_state "
                "WHERE session_id = ?",
                (event.session_id,),
            ).fetchone()
            coverage = Coverage(state[0])
            if coverage is not Coverage.KNOWN_LOSS:
                if not event.has_source_identity or (coverage is Coverage.UNKNOWN and previous > 0):
                    coverage = Coverage.UNKNOWN
                else:
                    coverage = Coverage.CONTIGUOUS
            last_event_at = state[1]
            if last_event_at is None or event.observed_at > last_event_at:
                last_event_at = event.observed_at
            if event.source_event_id is not None:
                last_ref: str | None = event.source_event_id
            elif event.source_offset is not None:
                last_ref = str(event.source_offset)
            else:
                last_ref = state[2]
            conn.execute(
                "UPDATE session_capture_state SET coverage = ?, last_event_at = ?, "
                "last_source_ref = ? WHERE session_id = ?",
                (coverage.value, last_event_at, last_ref, event.session_id),
            )
            return "stored"

    def record_gap(self, gap: CaptureGap) -> None:
        with self._tx() as conn:
            self._get_session(conn, gap.session_id)
            if conn.execute("SELECT 1 FROM capture_gap WHERE gap_id = ?", (gap.gap_id,)).fetchone():
                raise ConflictError(f"gap {gap.gap_id} already recorded")
            conn.execute(
                "INSERT INTO capture_gap VALUES (?, ?, ?, ?, ?, ?)",
                (gap.gap_id, gap.session_id, gap.from_ref, gap.to_ref, gap.reason, gap.recorded_at),
            )
            conn.execute(
                "UPDATE session_capture_state SET coverage = 'known_loss' WHERE session_id = ?",
                (gap.session_id,),
            )

    def save_observation(self, obs: WorktreeObservation) -> None:
        if obs.omitted_count < 0:
            raise InvalidRecordError("omitted_count cannot be negative")
        with self._tx() as conn:
            self._get_worktree(conn, obs.worktree_id)
            if conn.execute(
                "SELECT 1 FROM worktree_observation WHERE observation_id = ?",
                (obs.observation_id,),
            ).fetchone():
                raise ConflictError(f"observation {obs.observation_id} is immutable")
            conn.execute(
                "INSERT INTO worktree_observation VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    obs.observation_id,
                    obs.worktree_id,
                    obs.started_at,
                    obs.ended_at,
                    obs.head_start,
                    obs.head_end,
                    obs.index_fingerprint,
                    obs.working_fingerprint,
                    obs.stability.value,
                    obs.omitted_count,
                ),
            )
            conn.executemany(
                "INSERT INTO observed_entry VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        obs.observation_id,
                        n,
                        e.path,
                        e.path_token,
                        e.area.value,
                        e.status.value,
                        e.digest,
                        e.size,
                    )
                    for n, e in enumerate(obs.entries, start=1)
                ],
            )

    def commit_checkpoint(self, draft: Checkpoint) -> Checkpoint:
        with self._tx() as conn:
            return self.commit_checkpoint_in(conn, draft)

    def commit_checkpoint_in(self, conn: sqlite3.Connection, draft: Checkpoint) -> Checkpoint:
        """``commit_checkpoint`` inside a caller's ``write_transaction`` (stores that
        share the database and must commit atomically with a checkpoint)."""
        plan_json = codec.encode_plan(draft.plan)
        actions_json = codec.encode_actions(draft.actions)
        session = self._get_session(conn, draft.session_id)
        checkpoint_id = draft.checkpoint_id or ids.new_id()
        if conn.execute(
            "SELECT 1 FROM checkpoint WHERE checkpoint_id = ?", (checkpoint_id,)
        ).fetchone():
            raise ConflictError(f"checkpoint {checkpoint_id} is immutable")
        if draft.observation_id is not None:
            row = conn.execute(
                "SELECT worktree_id FROM worktree_observation WHERE observation_id = ?",
                (draft.observation_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"unknown observation {draft.observation_id}")
            if row[0] != session.worktree_id:
                raise InvalidRecordError("observation is of a different worktree")
        request_count = int(
            conn.execute(
                "SELECT COUNT(*) FROM request_update WHERE task_id = ?", (session.task_id,)
            ).fetchone()[0]
        )
        if not 1 <= draft.request_seq <= request_count:
            raise InvalidRecordError(f"request_seq {draft.request_seq} outside 1..{request_count}")
        seq = int(
            conn.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM checkpoint WHERE session_id = ?",
                (session.session_id,),
            ).fetchone()[0]
        )
        coverage = weakest_coverage(draft.coverage, self._coverage_state(conn, session.session_id))
        # Ownership comes from the task row inside this transaction, which
        # serialises with take_over; draft-supplied values are ignored.
        owner = self._get_task(conn, session.task_id)
        committed_at = clock.now()
        conn.execute(
            f"INSERT INTO checkpoint ({_CHECKPOINT_COLS}) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                checkpoint_id,
                session.session_id,
                seq,
                draft.source_first,
                draft.source_last,
                draft.request_seq,
                plan_json,
                actions_json,
                coverage.value,
                draft.observation_id,
                committed_at,
                owner.holder_generation,
                owner.holder_session_id,
            ),
        )
        conn.execute(
            "UPDATE session_capture_state SET last_checkpoint_at = ? WHERE session_id = ?",
            (committed_at, session.session_id),
        )
        conn.execute(
            "UPDATE task SET current_checkpoint_id = ? "
            "WHERE task_id = ? AND holder_session_id = ? AND state IN (?, ?)",
            (
                checkpoint_id,
                session.task_id,
                session.session_id,
                TaskState.ACTIVE.value,
                TaskState.INTERRUPTED.value,
            ),
        )
        return Checkpoint(
            checkpoint_id=checkpoint_id,
            session_id=session.session_id,
            seq=seq,
            source_first=draft.source_first,
            source_last=draft.source_last,
            request_seq=draft.request_seq,
            plan=draft.plan,
            actions=draft.actions,
            coverage=coverage,
            observation_id=draft.observation_id,
            committed_at=committed_at,
            holder_generation_at_commit=owner.holder_generation,
            holder_session_id_at_commit=owner.holder_session_id,
        )

    # -------------------------------------------------------------------- reads

    def repo(self, repo_id: str) -> RepoRegistration:
        with self._read() as conn:
            return self._get_repo(conn, repo_id)

    def worktree(self, worktree_id: str) -> Worktree:
        with self._read() as conn:
            return self._get_worktree(conn, worktree_id)

    def task(self, task_id: str) -> Task:
        with self._read() as conn:
            return self._get_task(conn, task_id)

    def tasks(self, repo_id: str, states: Iterable[TaskState] = OPEN_TASK_STATES) -> list[Task]:
        wanted = sorted(s.value for s in states)
        with self._read() as conn:
            self._get_repo(conn, repo_id)
            if not wanted:
                return []
            marks = ", ".join("?" for _ in wanted)
            rows = conn.execute(
                f"SELECT {_TASK_COLS} FROM task WHERE repo_id = ? AND state IN ({marks}) "
                "ORDER BY created_at, task_id",
                (repo_id, *wanted),
            ).fetchall()
        return [self._task_row(r) for r in rows]

    def requests(self, task_id: str) -> list[RequestUpdate]:
        with self._read() as conn:
            self._get_task(conn, task_id)
            rows = conn.execute(
                "SELECT task_id, seq, kind, text, text_digest, recorded_at FROM request_update "
                "WHERE task_id = ? ORDER BY seq",
                (task_id,),
            ).fetchall()
        return [RequestUpdate(r[0], r[1], RequestKind(r[2]), r[3], r[4], r[5]) for r in rows]

    def attempts(self, task_id: str) -> list[Attempt]:
        with self._read() as conn:
            self._get_task(conn, task_id)
            rows = conn.execute(
                "SELECT attempt_id, task_id, seq, reason, started_at FROM attempt "
                "WHERE task_id = ? ORDER BY seq",
                (task_id,),
            ).fetchall()
        return [self._attempt_row(r) for r in rows]

    def session(self, session_id: str) -> Session:
        with self._read() as conn:
            return self._get_session(conn, session_id)

    def find_session(self, adapter: str, adapter_session_ref: str) -> Session | None:
        with self._read() as conn:
            row = conn.execute(
                f"SELECT {_SESSION_COLS} FROM session WHERE adapter = ? AND adapter_session_ref = ?",
                (adapter, adapter_session_ref),
            ).fetchone()
        return None if row is None else self._session_row(row)

    def sessions(self, task_id: str) -> list[Session]:
        with self._read() as conn:
            self._get_task(conn, task_id)
            rows = conn.execute(
                f"SELECT {_SESSION_COLS} FROM session WHERE task_id = ? "
                "ORDER BY started_at, session_id",
                (task_id,),
            ).fetchall()
        return [self._session_row(r) for r in rows]

    def events(self, session_id: str) -> list[CapturedEvent]:
        with self._read() as conn:
            self._get_session(conn, session_id)
            rows = conn.execute(
                "SELECT session_id, kind, source_event_id, source_offset, observed_at, fields_json "
                "FROM captured_event WHERE session_id = ? ORDER BY local_seq",
                (session_id,),
            ).fetchall()
        return [
            CapturedEvent(r[0], EventKind(r[1]), r[2], r[3], r[4], codec.decode_fields(r[5]))
            for r in rows
        ]

    def gaps(self, session_id: str) -> list[CaptureGap]:
        with self._read() as conn:
            self._get_session(conn, session_id)
            rows = conn.execute(
                "SELECT gap_id, session_id, from_ref, to_ref, reason, recorded_at "
                "FROM capture_gap WHERE session_id = ? ORDER BY rowid",
                (session_id,),
            ).fetchall()
        return [CaptureGap(*r) for r in rows]

    def checkpoints(self, session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        with self.read_snapshot() as conn:
            # Schema version and rows share a snapshot, including when nested in
            # a caller's larger snapshot or write transaction.
            self._get_session(conn, session_id)
            columns = _CHECKPOINT_COLS
            if self.contract_version < 2 and self._stored_version(conn) < 2:
                columns = _CHECKPOINT_SELECT_V1
            rows = conn.execute(
                f"SELECT {columns} FROM checkpoint WHERE session_id = ? AND seq > ? ORDER BY seq",
                (session_id, after_seq),
            ).fetchall()
        return [self._checkpoint_row(r) for r in rows]

    def observation(self, observation_id: str) -> WorktreeObservation:
        with self._read() as conn:
            row = conn.execute(
                "SELECT observation_id, worktree_id, started_at, ended_at, head_start, head_end, "
                "index_fingerprint, working_fingerprint, stability, omitted_count "
                "FROM worktree_observation WHERE observation_id = ?",
                (observation_id,),
            ).fetchone()
            if row is None:
                raise NotFoundError(f"unknown observation {observation_id}")
            entries = conn.execute(
                "SELECT path, path_token, area, status, digest, size FROM observed_entry "
                "WHERE observation_id = ? ORDER BY entry_no",
                (observation_id,),
            ).fetchall()
        return WorktreeObservation(
            observation_id=row[0],
            worktree_id=row[1],
            started_at=row[2],
            ended_at=row[3],
            head_start=row[4],
            head_end=row[5],
            index_fingerprint=row[6],
            working_fingerprint=row[7],
            entries=tuple(
                ObservedEntry(e[0], e[1], Area(e[2]), EntryStatus(e[3]), e[4], e[5])
                for e in entries
            ),
            stability=FsStability(row[8]),
            omitted_count=row[9],
        )

    def coverage(self, session_id: str) -> tuple[Coverage, str | None, str | None]:
        with self._read() as conn:
            self._get_session(conn, session_id)
            row = conn.execute(
                "SELECT coverage, last_event_at, last_checkpoint_at FROM session_capture_state "
                "WHERE session_id = ?",
                (session_id,),
            ).fetchone()
        return Coverage(row[0]), row[1], row[2]

    def handoffs(self, task_id: str) -> list[Handoff]:
        with self._read() as conn:
            self._get_task(conn, task_id)
            rows = conn.execute(
                "SELECT * FROM handoff WHERE task_id = ? ORDER BY resulting_generation",
                (task_id,),
            ).fetchall()
        return [self._handoff_row(r) for r in rows]

    # ------------------------------------------------------------------ handoff

    def take_over(self, req: TakeoverRequest) -> TakeoverResult:
        with self._tx() as conn:
            return self.take_over_in(conn, req)

    def take_over_in(self, conn: sqlite3.Connection, req: TakeoverRequest) -> TakeoverResult:
        """Atomic checks and handoff inside the caller's write transaction."""
        task = self._get_task(conn, req.task_id)
        source_row = conn.execute(
            "SELECT task_id FROM session WHERE session_id = ?", (req.source_session_id,)
        ).fetchone()
        tip = self._tip(conn, req.source_session_id) if source_row is not None else None

        def fail(reason: TakeoverReason) -> TakeoverResult:
            return TakeoverResult(False, None, reason, tip, task.holder_generation)

        if task.state in CLOSED_TASK_STATES:
            return fail("task_closed")
        successor_row = conn.execute(
            "SELECT task_id FROM session WHERE session_id = ?", (req.successor_session_id,)
        ).fetchone()
        selected_row = conn.execute(
            "SELECT session_id FROM checkpoint WHERE checkpoint_id = ?",
            (req.selected_checkpoint_id,),
        ).fetchone()
        if (
            source_row is None
            or successor_row is None
            or selected_row is None
            or source_row[0] != task.task_id
            or successor_row[0] != task.task_id
            or selected_row[0] != req.source_session_id
            or req.source_session_id == req.successor_session_id
        ):
            return fail("not_member")
        if task.holder_generation != req.expected_generation:
            return fail("generation_changed")
        if tip != req.expected_source_tip:
            return fail("tip_advanced")
        # Contract v2: a different holder can advance the task pointer without
        # moving the source tip or the generation. None checks an empty pointer.
        if task.current_checkpoint_id != req.expected_current_checkpoint_id:
            return fail("current_checkpoint_changed")
        resulting = task.holder_generation + 1
        handoff = Handoff(
            handoff_id=ids.new_id(),
            task_id=task.task_id,
            source_session_id=req.source_session_id,
            selected_checkpoint_id=req.selected_checkpoint_id,
            expected_source_tip=req.expected_source_tip,
            expected_generation=req.expected_generation,
            successor_session_id=req.successor_session_id,
            resulting_generation=resulting,
            committed_at=clock.now(),
        )
        try:
            conn.execute(
                "INSERT INTO handoff VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    handoff.handoff_id,
                    handoff.task_id,
                    handoff.source_session_id,
                    handoff.selected_checkpoint_id,
                    handoff.expected_source_tip,
                    handoff.expected_generation,
                    handoff.successor_session_id,
                    resulting,
                    handoff.committed_at,
                ),
            )
        except sqlite3.IntegrityError:
            return fail("generation_changed")  # UNIQUE (task_id, resulting_generation)
        conn.execute(
            "UPDATE task SET state = ?, holder_generation = ?, holder_session_id = ?, "
            "current_checkpoint_id = ? WHERE task_id = ?",
            (
                TaskState.ACTIVE.value,
                resulting,
                req.successor_session_id,
                req.selected_checkpoint_id,
                task.task_id,
            ),
        )
        return TakeoverResult(True, handoff, "ok", tip, resulting)
