"""Shared ``LedgerStore`` contract suite (01-contracts §3.1).

Parametrised over every factory in ``conftest.STORE_FACTORIES``. Any store that
claims to implement ``LedgerStore`` must pass all of it unchanged.
"""

from __future__ import annotations

import dataclasses
import threading
from dataclasses import dataclass

import pytest

from parallax.contracts import ids
from parallax.contracts.digest import WITHHELD, sha256_hex
from parallax.contracts.records import (
    ActionOutcome,
    Area,
    AttemptReason,
    CapturedEvent,
    CaptureGap,
    Checkpoint,
    Coverage,
    EntryStatus,
    EventKind,
    FsStability,
    ObservedEntry,
    Outcome,
    PlanSnapshot,
    RequestKind,
    Session,
    TakeoverRequest,
    Task,
    TaskState,
    TestRun,
    WorktreeObservation,
)
from parallax.contracts.store import (
    ConflictError,
    InvalidRecordError,
    LedgerStore,
    NotFoundError,
    TakeoverResult,
    TaskClosedError,
)

T0 = "2026-01-01T00:00:00.000Z"


@dataclass
class World:
    store: LedgerStore
    repo_id: str
    worktree_id: str
    task: Task
    a: Session  # first session: initial holder
    b: Session  # second session on the same task


def open_session(store: LedgerStore, task_id: str, worktree_id: str, ref: str | None) -> Session:
    return store.open_session(task_id, "claude_code", "1.0.0", ref, worktree_id, "main", "abc123")


@pytest.fixture
def world(store: LedgerStore) -> World:
    repo = store.register_repo("/repos/demo/.git", "demo")
    wt = store.register_worktree(repo.repo_id, "/repos/demo", shared_mode=False)
    task, _ = store.start_task(repo.repo_id, "Fix the login redirect")
    a = open_session(store, task.task_id, wt.worktree_id, "sess-a")
    b = store.open_session(task.task_id, "codex", "0.9.0", "sess-b", wt.worktree_id, "main", None)
    return World(store, repo.repo_id, wt.worktree_id, store.task(task.task_id), a, b)


def event(
    session_id: str,
    *,
    eid: str | None = None,
    offset: int | None = None,
    kind: EventKind = EventKind.TOOL_COMPLETED,
    at: str = T0,
) -> CapturedEvent:
    return CapturedEvent(session_id, kind, eid, offset, at, {"tool": "Edit"})


def draft(
    session_id: str,
    *,
    coverage: Coverage = Coverage.CONTIGUOUS,
    observation_id: str | None = None,
    request_seq: int = 1,
    checkpoint_id: str = "",
) -> Checkpoint:
    return Checkpoint(
        checkpoint_id=checkpoint_id,
        session_id=session_id,
        seq=0,
        source_first=None,
        source_last=None,
        request_seq=request_seq,
        plan=PlanSnapshot("explicit_cli", T0, (("pending", "write test"),)),
        actions=(
            ActionOutcome(
                EventKind.COMMAND_FINISHED,
                "pytest",
                Outcome.FAILED,
                TestRun("sha256:x", "pytest", "tests/", "py3.12 linux", Outcome.FAILED, 1, None),
            ),
        ),
        coverage=coverage,
        observation_id=observation_id,
        committed_at="",
    )


def observation(worktree_id: str) -> WorktreeObservation:
    return WorktreeObservation(
        observation_id=ids.new_id(),
        worktree_id=worktree_id,
        started_at=T0,
        ended_at=T0,
        head_start="abc",
        head_end="abc",
        index_fingerprint="sha256:i",
        working_fingerprint="sha256:w",
        entries=(
            ObservedEntry("src/app.py", None, Area.UNSTAGED, EntryStatus.INCLUDED, "sha256:a", 10),
            ObservedEntry(None, "tok-1", Area.UNTRACKED, EntryStatus.EXCLUDED, None, None),
        ),
        stability=FsStability.STABLE,
        omitted_count=0,
    )


def takeover(w: World, source: Session, successor: Session, **overrides: object) -> TakeoverRequest:
    tip = w.store.checkpoints(source.session_id)[-1].checkpoint_id
    task = w.store.task(w.task.task_id)
    req = TakeoverRequest(
        task_id=w.task.task_id,
        source_session_id=source.session_id,
        selected_checkpoint_id=tip,
        expected_source_tip=tip,
        expected_generation=task.holder_generation,
        successor_session_id=successor.session_id,
        expected_current_checkpoint_id=task.current_checkpoint_id,
    )
    return dataclasses.replace(req, **overrides)  # type: ignore[arg-type]


# ------------------------------------------------------------------- identity


class TestIdentity:
    def test_register_repo_is_idempotent_per_common_dir(self, store: LedgerStore) -> None:
        first = store.register_repo("/r/.git", "r")
        again = store.register_repo("/r/.git", "renamed")
        other = store.register_repo("/other/.git", "r")
        assert again == first
        assert other.repo_id != first.repo_id
        assert ids.is_id(first.repo_id)
        assert first.team_repo_id is None
        assert store.repo(first.repo_id) == first

    def test_worktrees_of_one_repo_get_distinct_ids(self, store: LedgerStore) -> None:
        repo = store.register_repo("/r/.git", "r")
        w1 = store.register_worktree(repo.repo_id, "/r", shared_mode=False)
        w2 = store.register_worktree(repo.repo_id, "/r-feature", shared_mode=True)
        assert w1.worktree_id != w2.worktree_id
        assert (w1.repo_id, w2.repo_id) == (repo.repo_id, repo.repo_id)
        assert store.worktree(w2.worktree_id).shared_mode is True

    def test_unknown_references_raise_not_found(self, store: LedgerStore) -> None:
        with pytest.raises(NotFoundError):
            store.register_worktree(ids.new_id(), "/x", shared_mode=False)
        with pytest.raises(NotFoundError):
            store.start_task(ids.new_id(), "goal")
        with pytest.raises(NotFoundError):
            store.task(ids.new_id())
        with pytest.raises(NotFoundError):
            store.session(ids.new_id())
        with pytest.raises(NotFoundError):
            store.observation(ids.new_id())

    def test_start_task_records_initial_attempt_and_request(self, store: LedgerStore) -> None:
        repo = store.register_repo("/r/.git", "r")
        task, attempt = store.start_task(repo.repo_id, "Add retries")
        assert task.state is TaskState.ACTIVE
        assert task.initial_goal == "Add retries"
        assert (task.holder_generation, task.holder_session_id) == (0, None)
        assert task.current_checkpoint_id is None
        assert (attempt.seq, attempt.reason) == (1, AttemptReason.INITIAL)
        [request] = store.requests(task.task_id)
        assert (request.seq, request.kind, request.text) == (1, RequestKind.INITIAL, "Add retries")
        assert request.text_digest == sha256_hex("Add retries")

    def test_empty_goal_is_rejected(self, store: LedgerStore) -> None:
        repo = store.register_repo("/r/.git", "r")
        with pytest.raises(InvalidRecordError):
            store.start_task(repo.repo_id, "   ")

    def test_request_history_is_ordered_and_withheld_text_has_no_fake_digest(
        self, world: World
    ) -> None:
        s = world.store
        amend = s.append_request(world.task.task_id, RequestKind.AMENDMENT, "also keep logs")
        hidden = s.append_request(world.task.task_id, RequestKind.AMBIGUOUS, None)
        assert (amend.seq, hidden.seq) == (2, 3)
        assert hidden.text is None and hidden.text_digest == WITHHELD
        assert [r.seq for r in s.requests(world.task.task_id)] == [1, 2, 3]
        with pytest.raises(InvalidRecordError):
            s.append_request(world.task.task_id, RequestKind.INITIAL, "again")

    def test_requests_never_create_attempts(self, world: World) -> None:
        s = world.store
        s.append_request(world.task.task_id, RequestKind.REPLACEMENT, "new goal")
        assert len(s.attempts(world.task.task_id)) == 1
        attempt = s.new_attempt(world.task.task_id, AttemptReason.REPLACEMENT)
        assert attempt.seq == 2
        with pytest.raises(InvalidRecordError):
            s.new_attempt(world.task.task_id, AttemptReason.INITIAL)

    def test_sessions_bind_to_latest_attempt(self, world: World) -> None:
        s = world.store
        first_attempt = s.attempts(world.task.task_id)[0]
        assert world.a.attempt_id == first_attempt.attempt_id
        second = s.new_attempt(world.task.task_id, AttemptReason.EXPLICIT_NEW)
        c = open_session(s, world.task.task_id, world.worktree_id, "sess-c")
        assert c.attempt_id == second.attempt_id
        assert [x.session_id for x in s.sessions(world.task.task_id)] == [
            world.a.session_id,
            world.b.session_id,
            c.session_id,
        ]

    def test_first_session_becomes_holder_without_new_generation(self, world: World) -> None:
        task = world.store.task(world.task.task_id)
        assert task.holder_session_id == world.a.session_id
        assert task.holder_generation == 0

    def test_open_session_reuses_adapter_ref_on_same_task(self, world: World) -> None:
        again = open_session(world.store, world.task.task_id, world.worktree_id, "sess-a")
        assert again == world.a
        assert world.store.find_session("claude_code", "sess-a") == world.a
        assert world.store.find_session("claude_code", "nope") is None

    def test_adapter_ref_cannot_move_to_another_task(self, world: World) -> None:
        other, _ = world.store.start_task(world.repo_id, "Other work")
        with pytest.raises(ConflictError):
            open_session(world.store, other.task_id, world.worktree_id, "sess-a")

    def test_sessions_without_ref_are_never_merged(self, world: World) -> None:
        x = open_session(world.store, world.task.task_id, world.worktree_id, None)
        y = open_session(world.store, world.task.task_id, world.worktree_id, None)
        assert x.session_id != y.session_id

    def test_worktree_must_belong_to_task_repo(self, world: World) -> None:
        other_repo = world.store.register_repo("/elsewhere/.git", "else")
        wt = world.store.register_worktree(other_repo.repo_id, "/elsewhere", shared_mode=False)
        with pytest.raises(InvalidRecordError):
            open_session(world.store, world.task.task_id, wt.worktree_id, None)

    def test_task_listing_defaults_to_open_tasks(self, world: World) -> None:
        s = world.store
        done, _ = s.start_task(world.repo_id, "Finished thing")
        s.set_task_state(done.task_id, TaskState.COMPLETED)
        assert [t.task_id for t in s.tasks(world.repo_id)] == [world.task.task_id]
        everything = s.tasks(world.repo_id, states=list(TaskState))
        assert [t.task_id for t in everything] == [world.task.task_id, done.task_id]

    def test_closed_tasks_are_final(self, world: World) -> None:
        s = world.store
        tid = world.task.task_id
        assert s.set_task_state(tid, TaskState.INTERRUPTED).state is TaskState.INTERRUPTED
        assert s.set_task_state(tid, TaskState.ACTIVE).state is TaskState.ACTIVE
        s.set_task_state(tid, TaskState.ABANDONED)
        with pytest.raises(TaskClosedError):
            s.set_task_state(tid, TaskState.ACTIVE)
        with pytest.raises(TaskClosedError):
            s.append_request(tid, RequestKind.AMENDMENT, "late")
        with pytest.raises(TaskClosedError):
            s.new_attempt(tid, AttemptReason.EXPLICIT_NEW)
        with pytest.raises(TaskClosedError):
            open_session(s, tid, world.worktree_id, "late")


# -------------------------------------------------------------------- capture


class TestCapture:
    def test_no_events_means_unknown_coverage(self, world: World) -> None:
        assert world.store.coverage(world.a.session_id) == (Coverage.UNKNOWN, None, None)

    def test_dedupe_by_source_event_id(self, world: World) -> None:
        s, sid = world.store, world.a.session_id
        assert s.ingest(event(sid, eid="e1")) == "stored"
        assert s.ingest(event(sid, eid="e1")) == "duplicate"
        assert s.ingest(event(sid, eid="e2")) == "stored"
        assert len(s.events(sid)) == 2
        assert s.coverage(sid)[0] is Coverage.CONTIGUOUS

    def test_dedupe_by_source_offset(self, world: World) -> None:
        s, sid = world.store, world.a.session_id
        assert s.ingest(event(sid, offset=0)) == "stored"
        assert s.ingest(event(sid, offset=0)) == "duplicate"
        assert s.ingest(event(sid, offset=120)) == "stored"
        assert s.coverage(sid)[0] is Coverage.CONTIGUOUS

    def test_ids_are_scoped_to_their_session(self, world: World) -> None:
        s = world.store
        assert s.ingest(event(world.a.session_id, eid="e1")) == "stored"
        assert s.ingest(event(world.b.session_id, eid="e1")) == "stored"

    def test_events_without_identity_are_kept_and_never_contiguous(self, world: World) -> None:
        s, sid = world.store, world.a.session_id
        s.ingest(event(sid, eid="e1"))
        assert s.ingest(event(sid)) == "stored"
        assert s.ingest(event(sid)) == "stored"
        assert len(s.events(sid)) == 3
        assert s.coverage(sid)[0] is Coverage.UNKNOWN
        s.ingest(event(sid, eid="e2"))
        assert s.coverage(sid)[0] is Coverage.UNKNOWN  # sticky

    def test_gap_proves_loss(self, world: World) -> None:
        s, sid = world.store, world.a.session_id
        s.ingest(event(sid, offset=0))
        s.record_gap(CaptureGap(ids.new_id(), sid, "0", "500", "offset jump", T0))
        assert s.coverage(sid)[0] is Coverage.KNOWN_LOSS
        assert len(s.gaps(sid)) == 1

    def test_duplicate_gap_id_conflicts(self, world: World) -> None:
        gap = CaptureGap(ids.new_id(), world.a.session_id, None, None, "admission failed", T0)
        world.store.record_gap(gap)
        with pytest.raises(ConflictError):
            world.store.record_gap(gap)

    def test_last_event_at_tracks_latest_observation(self, world: World) -> None:
        s, sid = world.store, world.a.session_id
        s.ingest(event(sid, eid="e2", at="2026-01-01T00:00:05.000Z"))
        s.ingest(event(sid, eid="e1", at="2026-01-01T00:00:01.000Z"))  # late arrival
        assert s.coverage(sid)[1] == "2026-01-01T00:00:05.000Z"

    def test_ingest_for_unknown_session_fails(self, store: LedgerStore) -> None:
        with pytest.raises(NotFoundError):
            store.ingest(event(ids.new_id(), eid="x"))

    def test_observation_round_trip_and_immutability(self, world: World) -> None:
        obs = observation(world.worktree_id)
        world.store.save_observation(obs)
        assert world.store.observation(obs.observation_id) == obs
        with pytest.raises(ConflictError):
            world.store.save_observation(obs)

    def test_observation_needs_known_worktree(self, world: World) -> None:
        with pytest.raises(NotFoundError):
            world.store.save_observation(observation(ids.new_id()))


# ----------------------------------------------------------------- checkpoints


class TestCheckpoints:
    def test_seq_is_gapless_per_session_and_ids_assigned(self, world: World) -> None:
        s = world.store
        for _ in range(3):
            s.ingest(event(world.a.session_id, eid=ids.new_id()))
            s.commit_checkpoint(draft(world.a.session_id))
        s.commit_checkpoint(draft(world.b.session_id))
        chain = s.checkpoints(world.a.session_id)
        assert [c.seq for c in chain] == [1, 2, 3]
        assert all(ids.is_id(c.checkpoint_id) and c.committed_at for c in chain)
        assert [c.seq for c in s.checkpoints(world.a.session_id, after_seq=1)] == [2, 3]
        assert [c.seq for c in s.checkpoints(world.b.session_id)] == [1]

    def test_contents_survive_round_trip(self, world: World) -> None:
        s = world.store
        obs = observation(world.worktree_id)
        s.save_observation(obs)
        s.ingest(event(world.a.session_id, eid="e1"))
        d = draft(world.a.session_id, observation_id=obs.observation_id)
        committed = s.commit_checkpoint(d)
        [stored] = s.checkpoints(world.a.session_id)
        assert stored == committed
        assert stored.plan == d.plan and stored.actions == d.actions
        assert stored.actions[0].test is not None
        assert stored.actions[0].test.outcome is Outcome.FAILED
        assert s.coverage(world.a.session_id)[2] == committed.committed_at

    def test_explicit_checkpoint_id_is_kept_and_cannot_be_reused(self, world: World) -> None:
        cid = ids.new_id()
        assert (
            world.store.commit_checkpoint(
                draft(world.a.session_id, checkpoint_id=cid)
            ).checkpoint_id
            == cid
        )
        with pytest.raises(ConflictError):
            world.store.commit_checkpoint(draft(world.b.session_id, checkpoint_id=cid))

    def test_checkpoint_never_claims_better_coverage_than_session(self, world: World) -> None:
        s, sid = world.store, world.a.session_id
        s.ingest(event(sid))  # no identity → UNKNOWN
        assert s.commit_checkpoint(draft(sid)).coverage is Coverage.UNKNOWN
        s.record_gap(CaptureGap(ids.new_id(), sid, None, None, "lost", T0))
        assert s.commit_checkpoint(draft(sid)).coverage is Coverage.KNOWN_LOSS

    def test_checkpoint_may_report_worse_coverage_than_session(self, world: World) -> None:
        s, sid = world.store, world.a.session_id
        s.ingest(event(sid, eid="e1"))
        assert (
            s.commit_checkpoint(draft(sid, coverage=Coverage.UNKNOWN)).coverage is Coverage.UNKNOWN
        )

    def test_request_seq_must_exist(self, world: World) -> None:
        with pytest.raises(InvalidRecordError):
            world.store.commit_checkpoint(draft(world.a.session_id, request_seq=2))
        with pytest.raises(InvalidRecordError):
            world.store.commit_checkpoint(draft(world.a.session_id, request_seq=0))

    def test_observation_must_exist_and_match_worktree(self, world: World) -> None:
        s = world.store
        with pytest.raises(NotFoundError):
            s.commit_checkpoint(draft(world.a.session_id, observation_id=ids.new_id()))
        other_wt = s.register_worktree(world.repo_id, "/repos/demo-2", shared_mode=False)
        obs = observation(other_wt.worktree_id)
        s.save_observation(obs)
        with pytest.raises(InvalidRecordError):
            s.commit_checkpoint(draft(world.a.session_id, observation_id=obs.observation_id))

    def test_only_the_holder_moves_the_current_pointer(self, world: World) -> None:
        s = world.store
        mine = s.commit_checkpoint(draft(world.a.session_id))
        s.commit_checkpoint(draft(world.b.session_id))
        assert s.task(world.task.task_id).current_checkpoint_id == mine.checkpoint_id

    def test_records_are_frozen(self, world: World) -> None:
        committed = world.store.commit_checkpoint(draft(world.a.session_id))
        with pytest.raises(dataclasses.FrozenInstanceError):
            committed.seq = 99  # type: ignore[misc]


# ------------------------------------------------------------------- takeover


class TestTakeover:
    def test_successful_takeover(self, world: World) -> None:
        s = world.store
        cp = s.commit_checkpoint(draft(world.a.session_id))
        result = s.take_over(takeover(world, world.a, world.b))
        assert result.ok and result.reason == "ok"
        assert result.current_generation == 1 and result.current_tip == cp.checkpoint_id
        assert result.handoff is not None
        assert result.handoff.resulting_generation == 1
        assert result.handoff.selected_checkpoint_id == cp.checkpoint_id
        task = s.task(world.task.task_id)
        assert task.holder_session_id == world.b.session_id
        assert task.holder_generation == 1
        assert task.current_checkpoint_id == cp.checkpoint_id
        assert s.handoffs(world.task.task_id) == [result.handoff]

    def test_older_checkpoint_can_be_selected_explicitly(self, world: World) -> None:
        s = world.store
        old = s.commit_checkpoint(draft(world.a.session_id))
        s.commit_checkpoint(draft(world.a.session_id))
        req = takeover(world, world.a, world.b, selected_checkpoint_id=old.checkpoint_id)
        result = s.take_over(req)
        assert result.ok
        assert s.task(world.task.task_id).current_checkpoint_id == old.checkpoint_id

    def test_tip_advanced_changes_nothing(self, world: World) -> None:
        """A · Checkpoint 13 arrives after selection of 12."""
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        req = takeover(world, world.a, world.b)
        late = s.commit_checkpoint(draft(world.a.session_id))
        before = s.task(world.task.task_id)
        result = s.take_over(req)
        assert (result.ok, result.reason) == (False, "tip_advanced")
        assert result.current_tip == late.checkpoint_id
        assert result.current_generation == 0
        assert s.task(world.task.task_id) == before
        assert s.handoffs(world.task.task_id) == []

    def test_generation_changed_changes_nothing(self, world: World) -> None:
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        stale = takeover(world, world.a, world.b)
        assert s.take_over(stale).ok
        c = open_session(s, world.task.task_id, world.worktree_id, "sess-c")
        result = s.take_over(dataclasses.replace(stale, successor_session_id=c.session_id))
        assert (result.ok, result.reason, result.current_generation) == (
            False,
            "generation_changed",
            1,
        )
        assert s.task(world.task.task_id).holder_session_id == world.b.session_id

    def test_membership_is_checked(self, world: World) -> None:
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        b_cp = s.commit_checkpoint(draft(world.b.session_id))
        other, _ = s.start_task(world.repo_id, "Other")
        stranger = open_session(s, other.task_id, world.worktree_id, "stranger")
        cases = [
            takeover(world, world.a, world.b, selected_checkpoint_id=b_cp.checkpoint_id),
            takeover(world, world.a, world.b, successor_session_id=stranger.session_id),
            takeover(world, world.a, world.b, source_session_id=ids.new_id()),
            takeover(world, world.a, world.b, selected_checkpoint_id=ids.new_id()),
            takeover(world, world.a, world.a),
        ]
        for req in cases:
            result = s.take_over(req)
            assert (result.ok, result.reason) == (False, "not_member"), req
        assert s.task(world.task.task_id).holder_generation == 0

    def test_closed_task_cannot_be_taken_over(self, world: World) -> None:
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        req = takeover(world, world.a, world.b)
        s.set_task_state(world.task.task_id, TaskState.COMPLETED)
        result = s.take_over(req)
        assert (result.ok, result.reason) == (False, "task_closed")

    def test_takeover_reactivates_interrupted_task(self, world: World) -> None:
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        s.set_task_state(world.task.task_id, TaskState.INTERRUPTED)
        assert s.take_over(takeover(world, world.a, world.b)).ok
        assert s.task(world.task.task_id).state is TaskState.ACTIVE

    def test_late_source_checkpoint_keeps_history_but_not_pointer(self, world: World) -> None:
        """A · Delayed hook after takeover."""
        s = world.store
        selected = s.commit_checkpoint(draft(world.a.session_id))
        assert s.take_over(takeover(world, world.a, world.b)).ok
        late = s.commit_checkpoint(draft(world.a.session_id))
        assert late.seq == 2
        task = s.task(world.task.task_id)
        assert task.current_checkpoint_id == selected.checkpoint_id
        assert task.holder_session_id == world.b.session_id
        assert [c.checkpoint_id for c in s.checkpoints(world.a.session_id)][
            -1
        ] == late.checkpoint_id
        mine = s.commit_checkpoint(draft(world.b.session_id))
        assert s.task(world.task.task_id).current_checkpoint_id == mine.checkpoint_id

    def test_chained_takeovers_increase_generation(self, world: World) -> None:
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        assert s.take_over(takeover(world, world.a, world.b)).ok
        s.commit_checkpoint(draft(world.b.session_id))
        assert s.take_over(takeover(world, world.b, world.a)).ok
        gens = [h.resulting_generation for h in s.handoffs(world.task.task_id)]
        assert gens == [1, 2]
        assert s.task(world.task.task_id).holder_session_id == world.a.session_id

    def test_racing_takeovers_exactly_one_wins(self, world: World) -> None:
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        successors = [
            open_session(s, world.task.task_id, world.worktree_id, f"racer-{i}") for i in range(8)
        ]
        base = takeover(world, world.a, world.b)
        barrier = threading.Barrier(len(successors))
        results: list[bool] = []
        lock = threading.Lock()

        def race(successor: Session) -> None:
            barrier.wait()
            r = s.take_over(dataclasses.replace(base, successor_session_id=successor.session_id))
            with lock:
                results.append(r.ok)

        threads = [threading.Thread(target=race, args=(x,)) for x in successors]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert sorted(results) == [False] * 7 + [True]
        assert len(s.handoffs(world.task.task_id)) == 1
        assert s.task(world.task.task_id).holder_generation == 1

    def test_takeover_serialises_with_checkpoint_appends(self, world: World) -> None:
        """Either the takeover sees the tip it expected, or it reports tip_advanced;
        it never succeeds against a tip that moved."""
        s = world.store
        s.commit_checkpoint(draft(world.a.session_id))
        for _ in range(20):
            result = _race_append_and_take(s, world, takeover(world, world.a, world.b))
            if result.ok:
                break
            assert result.reason == "tip_advanced"
        handoffs = s.handoffs(world.task.task_id)
        assert len(handoffs) <= 1
        for h in handoffs:
            assert h.selected_checkpoint_id == h.expected_source_tip


def _race_append_and_take(s: LedgerStore, world: World, req: TakeoverRequest) -> TakeoverResult:
    barrier = threading.Barrier(2)
    outcome: list[TakeoverResult] = []

    def append() -> None:
        barrier.wait()
        s.commit_checkpoint(draft(world.a.session_id))

    def take() -> None:
        barrier.wait()
        outcome.append(s.take_over(req))

    threads = [threading.Thread(target=append), threading.Thread(target=take)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return outcome[0]


@pytest.mark.parametrize("holder_has_checkpoint", [False, True])
def test_different_holder_advance_invalidates_historical_selection(
    world: World, holder_has_checkpoint: bool
) -> None:
    s = world.store
    s.commit_checkpoint(draft(world.a.session_id))
    assert s.take_over(takeover(world, world.a, world.b)).ok
    if holder_has_checkpoint:
        s.commit_checkpoint(draft(world.b.session_id))
    c = open_session(s, world.task.task_id, world.worktree_id, "c")
    selected = takeover(world, world.a, c)
    s.commit_checkpoint(draft(world.b.session_id))
    before = s.task(world.task.task_id)
    result = s.take_over(selected)
    assert result.reason == "current_checkpoint_changed"
    assert not result.ok
    assert s.task(world.task.task_id) == before
    assert len(s.handoffs(world.task.task_id)) == 1


def test_null_current_pointer_is_checked_not_a_bypass(world: World) -> None:
    s = world.store
    s.commit_checkpoint(draft(world.b.session_id))  # non-holder; pointer remains None
    request = takeover(world, world.b, world.a)
    assert request.expected_current_checkpoint_id is None
    s.commit_checkpoint(draft(world.a.session_id))
    assert s.take_over(request).reason == "current_checkpoint_changed"
    assert s.handoffs(world.task.task_id) == []


def test_checkpoint_ownership_is_authoritative_at_commit(world: World) -> None:
    s = world.store
    forged = dataclasses.replace(
        draft(world.a.session_id),
        holder_generation_at_commit=999,
        holder_session_id_at_commit=world.b.session_id,
    )
    initial = s.commit_checkpoint(forged)
    assert (initial.holder_generation_at_commit, initial.holder_session_id_at_commit) == (
        0,
        world.a.session_id,
    )
    assert s.take_over(takeover(world, world.a, world.b)).ok
    late = s.commit_checkpoint(draft(world.a.session_id))
    normal = s.commit_checkpoint(draft(world.b.session_id))
    assert (late.holder_generation_at_commit, late.holder_session_id_at_commit) == (
        1,
        world.b.session_id,
    )
    assert normal.holder_session_id_at_commit == world.b.session_id
    assert s.take_over(takeover(world, world.b, world.a)).ok
    reacquired = s.commit_checkpoint(draft(world.a.session_id))
    assert (reacquired.holder_generation_at_commit, reacquired.holder_session_id_at_commit) == (
        2,
        world.a.session_id,
    )
    assert s.checkpoints(world.a.session_id)[0] == initial


def test_different_holder_append_races_historical_takeover_atomically(world: World) -> None:
    s = world.store
    original = s.commit_checkpoint(draft(world.a.session_id))
    assert s.take_over(takeover(world, world.a, world.b)).ok
    c = open_session(s, world.task.task_id, world.worktree_id, "c-race")
    request = takeover(world, world.a, c)
    barrier = threading.Barrier(2)
    checkpoints: list[Checkpoint] = []
    outcomes: list[TakeoverResult] = []

    def append() -> None:
        barrier.wait(timeout=5)
        checkpoints.append(s.commit_checkpoint(draft(world.b.session_id)))

    def take() -> None:
        barrier.wait(timeout=5)
        outcomes.append(s.take_over(request))

    workers = [threading.Thread(target=append), threading.Thread(target=take)]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(timeout=5)
        assert not worker.is_alive()
    assert len(checkpoints) == len(outcomes) == 1
    checkpoint, outcome = checkpoints[0], outcomes[0]
    task = s.task(world.task.task_id)
    if outcome.ok:
        assert checkpoint.holder_session_id_at_commit == c.session_id
        assert task.current_checkpoint_id == original.checkpoint_id
    else:
        assert outcome.reason == "current_checkpoint_changed"
        assert checkpoint.holder_session_id_at_commit == world.b.session_id
        assert task.current_checkpoint_id == checkpoint.checkpoint_id
