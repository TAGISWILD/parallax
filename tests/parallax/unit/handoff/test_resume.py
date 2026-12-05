from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import timedelta
from threading import Barrier
from typing import NoReturn

import pytest

from parallax.contracts import clock
from parallax.contracts.records import Checkpoint, Coverage, Session, TakeoverRequest, TaskState
from parallax.contracts.store import (
    InvalidRecordError,
    LedgerStore,
    NotFoundError,
    TakeoverResult,
)
from parallax.handoff.resume import ResumeService


@dataclass
class World:
    store: LedgerStore
    service: ResumeService
    task_id: str
    source: Session
    successor: Session
    competitor: Session

    def checkpoint(self, session: Session | None = None) -> Checkpoint:
        return self.store.commit_checkpoint(
            Checkpoint(
                "",
                (session or self.source).session_id,
                0,
                None,
                None,
                1,
                None,
                (),
                Coverage.UNKNOWN,
                None,
                "",
            )
        )


@pytest.fixture
def world(ledger_factory: Callable[[], LedgerStore]) -> World:
    store = ledger_factory()
    repo = store.register_repo("/demo/.git", "demo")
    wt = store.register_worktree(repo.repo_id, "/demo", False)
    task, _ = store.start_task(repo.repo_id, "Fix login")

    def session(ref: str) -> Session:
        return store.open_session(
            task.task_id, "manual", "unknown", ref, wt.worktree_id, None, None
        )

    return World(
        store, ResumeService(store), task.task_id, session("a"), session("b"), session("c")
    )


@pytest.mark.parametrize("keep_older", [True, False])
def test_tip_race_requires_explicit_choice(world: World, keep_older: bool) -> None:
    for _ in range(12):
        old = world.checkpoint()
    selection = world.service.select(world.task_id)
    latest = world.checkpoint()
    before = world.store.task(world.task_id)
    outcome = world.service.take_over(selection, world.successor.session_id)
    assert outcome.result.reason == "tip_advanced"
    assert world.store.task(world.task_id) == before
    assert world.store.handoffs(world.task_id) == []
    refreshed = outcome.refreshed_selection
    assert refreshed is not None
    assert refreshed.selected_checkpoint == old
    assert refreshed.source_tip == latest
    chosen = refreshed if keep_older else world.service.select(world.task_id, latest.checkpoint_id)
    result = world.service.take_over(chosen, world.successor.session_id).result
    assert result.ok
    assert result.handoff is not None
    assert result.handoff.selected_checkpoint_id == (old if keep_older else latest).checkpoint_id
    assert len(world.store.handoffs(world.task_id)) == 1


def test_competing_successors_only_one_wins(world: World) -> None:
    world.checkpoint()
    selection = world.service.select(world.task_id)
    barrier = Barrier(2)

    def compete(session: Session) -> str:
        barrier.wait(timeout=5)
        outcome = world.service.take_over(selection, session.session_id)
        assert outcome.refreshed_selection is None
        return outcome.result.reason

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(compete, (world.successor, world.competitor)))
    assert sorted(results) == ["generation_changed", "ok"]
    assert len(world.store.handoffs(world.task_id)) == 1


def test_late_checkpoint_preserves_history_without_becoming_default(world: World) -> None:
    initial = world.checkpoint()
    selected = world.service.select(world.task_id)
    assert world.service.take_over(selected, world.successor.session_id).result.ok
    late = world.checkpoint()
    resumed = world.service.select(world.task_id)
    assert resumed.selected_checkpoint == initial
    assert resumed.source_tip == late
    assert resumed.post_handoff_activity == (late,)
    assert world.store.task(world.task_id).holder_session_id == world.successor.session_id
    current = world.checkpoint(world.successor)
    assert world.service.select(world.task_id).selected_checkpoint == current
    assert world.store.checkpoints(world.source.session_id) == [initial, late]


def test_reacquired_holder_work_is_not_late_activity(world: World) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    late = world.checkpoint()
    world.checkpoint(world.successor)
    assert world.service.take_over(
        world.service.select(world.task_id), world.source.session_id
    ).result.ok
    current = world.checkpoint()
    selection = world.service.select(world.task_id)
    assert selection.post_handoff_activity == (late,)
    assert selection.uncertain_activity == ()
    assert current not in selection.post_handoff_activity


def test_equal_timestamps_do_not_hide_late_events(world: World) -> None:
    with clock.use_clock(clock.FakeClock(step=timedelta(0))):
        world.checkpoint()
        assert world.service.take_over(
            world.service.select(world.task_id), world.successor.session_id
        ).result.ok
        late = world.checkpoint()
        assert world.service.select(world.task_id).post_handoff_activity == (late,)
        world.checkpoint(world.successor)
        assert world.service.take_over(
            world.service.select(world.task_id), world.source.session_id
        ).result.ok
        current = world.checkpoint()
        selection = world.service.select(world.task_id)
        assert selection.post_handoff_activity == (late,)
        assert selection.uncertain_activity == ()
        assert current not in selection.post_handoff_activity


def test_generation_change_requires_fresh_selection(world: World) -> None:
    world.checkpoint()
    stale = world.service.select(world.task_id)
    assert world.service.take_over(stale, world.successor.session_id).result.ok
    world.checkpoint()  # tip and generation have both changed
    result = world.service.take_over(stale, world.competitor.session_id)
    assert result.result.reason == "generation_changed"
    assert result.fresh_selection_required
    assert result.refreshed_selection is None
    assert len(world.store.handoffs(world.task_id)) == 1


def test_takeover_during_selection_is_rejected_at_mutation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.checkpoint()
    read = world.store.checkpoints
    raced = False

    def racing_read(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        nonlocal raced
        chain = read(session_id, after_seq)
        if session_id == world.source.session_id and not raced:
            raced = True
            latest = world.checkpoint()
            assert world.store.take_over(
                TakeoverRequest(
                    world.task_id,
                    session_id,
                    latest.checkpoint_id,
                    latest.checkpoint_id,
                    0,
                    world.successor.session_id,
                    latest.checkpoint_id,
                )
            ).ok
        return chain

    monkeypatch.setattr(world.store, "checkpoints", racing_read)
    selection = world.service.select(world.task_id)
    assert selection.holder_generation == 0
    assert (
        world.service.take_over(selection, world.competitor.session_id).result.reason
        == "generation_changed"
    )
    assert len(world.store.handoffs(world.task_id)) == 1


def test_select_does_not_mutate_or_accept_foreign_checkpoint(world: World) -> None:
    checkpoint = world.checkpoint()
    before = world.store.task(world.task_id)
    assert (
        world.service.select(world.task_id, checkpoint.checkpoint_id).selected_checkpoint
        == checkpoint
    )
    assert world.store.task(world.task_id) == before
    other, _ = world.store.start_task(before.repo_id, "Other task")
    with pytest.raises(NotFoundError):
        world.service.select(other.task_id, checkpoint.checkpoint_id)
    with pytest.raises(NotFoundError):
        world.service.select(world.task_id, "missing")


def test_task_without_checkpoint_is_not_resumable(world: World) -> None:
    with pytest.raises(InvalidRecordError, match="no current checkpoint"):
        world.service.select(world.task_id)


@pytest.mark.parametrize("invalid_successor", ["self", "missing", "foreign"])
def test_invalid_successor_does_not_change_holder(world: World, invalid_successor: str) -> None:
    world.checkpoint()
    selected = world.service.select(world.task_id)
    before = world.store.task(world.task_id)
    successor = world.source.session_id if invalid_successor == "self" else "missing"
    if invalid_successor == "foreign":
        other, _ = world.store.start_task(before.repo_id, "Other task")
        successor = world.store.open_session(
            other.task_id, "manual", "unknown", "foreign", world.source.worktree_id, None, None
        ).session_id
    assert world.service.take_over(selected, successor).result.reason == "not_member"
    assert world.store.task(world.task_id) == before


def test_closed_task_does_not_transfer(world: World) -> None:
    world.checkpoint()
    selection = world.service.select(world.task_id)
    world.store.set_task_state(world.task_id, TaskState.COMPLETED)
    assert (
        world.service.take_over(selection, world.successor.session_id).result.reason
        == "task_closed"
    )
    assert world.store.handoffs(world.task_id) == []


def test_default_selection_does_not_silently_keep_older_checkpoint(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    old = world.checkpoint()
    read = world.store.checkpoints
    appended = False

    def append_before_read(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        nonlocal appended
        if not appended:
            appended = True
            world.checkpoint()
        return read(session_id, after_seq)

    monkeypatch.setattr(world.store, "checkpoints", append_before_read)
    selection = world.service.select(world.task_id)
    assert selection.selected_checkpoint == old
    assert (
        world.service.take_over(selection, world.successor.session_id).result.reason
        == "tip_advanced"
    )
    assert world.store.handoffs(world.task_id) == []


def test_competing_takeover_during_refresh_cannot_refresh_generation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.checkpoint()
    selection = world.service.select(world.task_id)
    latest = world.checkpoint()
    mutate = world.store.take_over

    def compete_after_failure(request: TakeoverRequest) -> TakeoverResult:
        result = mutate(request)
        if result.reason == "tip_advanced":
            assert mutate(
                TakeoverRequest(
                    world.task_id,
                    world.source.session_id,
                    latest.checkpoint_id,
                    latest.checkpoint_id,
                    0,
                    world.competitor.session_id,
                    latest.checkpoint_id,
                )
            ).ok
        return result

    monkeypatch.setattr(world.store, "take_over", compete_after_failure)
    outcome = world.service.take_over(selection, world.successor.session_id)
    assert outcome.refreshed_selection is None
    assert outcome.fresh_selection_required
    assert world.store.task(world.task_id).holder_session_id == world.competitor.session_id


def test_displaced_holder_different_from_source_is_not_hidden(world: World) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    # B has no checkpoint; the pointer still names A's checkpoint when C displaces B.
    inherited = world.service.select(world.task_id)
    assert inherited.holder_tip is None
    explicit = world.service.select(world.task_id, inherited.selected_checkpoint.checkpoint_id)
    assert world.service.take_over(explicit, world.competitor.session_id).result.ok
    late = world.checkpoint(world.successor)
    selection = world.service.select(world.task_id)
    assert late in selection.post_handoff_activity + selection.uncertain_activity


def test_initial_holder_not_used_as_source_is_preserved(world: World) -> None:
    initial = world.checkpoint()
    other = world.checkpoint(world.successor)
    selection = world.service.select(world.task_id, other.checkpoint_id)
    assert world.service.take_over(selection, world.competitor.session_id).result.ok
    late = world.checkpoint()
    selection = world.service.select(world.task_id)
    assert selection.uncertain_activity == ()
    assert late in selection.post_handoff_activity
    assert initial not in selection.post_handoff_activity


@pytest.mark.parametrize("shift", [-1, 1])
def test_clock_steps_do_not_hide_reacquisition_activity(world: World, shift: int) -> None:
    fake = clock.FakeClock()
    with clock.use_clock(fake):
        world.checkpoint()
        assert world.service.take_over(
            world.service.select(world.task_id), world.successor.session_id
        ).result.ok
        late = world.checkpoint()
        fake.advance(timedelta(days=shift))
        world.checkpoint(world.successor)
        assert world.service.take_over(
            world.service.select(world.task_id), world.source.session_id
        ).result.ok
        normal = world.checkpoint()
        selection = world.service.select(world.task_id)
        assert late in selection.post_handoff_activity
        assert selection.uncertain_activity == ()
        assert normal not in selection.post_handoff_activity


def test_late_source_tip_is_labelled_for_refresh(world: World) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    inherited = world.service.select(world.task_id)
    selection = world.service.select(world.task_id, inherited.selected_checkpoint.checkpoint_id)
    world.checkpoint()
    outcome = world.service.take_over(selection, world.competitor.session_id)
    refreshed = outcome.refreshed_selection
    assert refreshed is not None
    assert refreshed.source_tip_is_late
    assert not refreshed.source_tip_is_uncertain


def test_pruned_old_handoff_tip_does_not_block_current_attributed_history(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    initial = world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    world.checkpoint(world.successor)
    read = world.store.checkpoints

    def pruned(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        return [c for c in read(session_id, after_seq) if c.checkpoint_id != initial.checkpoint_id]

    monkeypatch.setattr(world.store, "checkpoints", pruned)
    selection = world.service.select(world.task_id)
    assert selection.source_session == world.successor
    assert not selection.source_tip_is_uncertain
    with pytest.raises(NotFoundError, match="selected checkpoint is missing"):
        world.service.select(world.task_id, initial.checkpoint_id)


def test_unordered_store_reads_still_use_logical_sequence(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.checkpoint()
    latest = world.checkpoint()
    read = world.store.checkpoints
    monkeypatch.setattr(
        world.store,
        "checkpoints",
        lambda session_id, after_seq=0: list(reversed(read(session_id, after_seq))),
    )
    assert world.service.select(world.task_id).source_tip == latest


def test_first_holder_checkpoint_racing_inherited_selection_requires_reselection(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    read = world.store.checkpoints
    advanced = False

    def advance(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        nonlocal advanced
        if not advanced:
            advanced = True
            world.checkpoint(world.successor)
        return read(session_id, after_seq)

    monkeypatch.setattr(world.store, "checkpoints", advance)
    selection = world.service.select(world.task_id)
    result = world.service.take_over(selection, world.competitor.session_id)
    assert result.result.reason == "current_checkpoint_changed"
    assert result.fresh_selection_required
    assert len(world.store.handoffs(world.task_id)) == 1


def test_inherited_pointer_cannot_supersede_holder_advancing_later(
    world: World,
) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    inherited = world.service.select(world.task_id)
    world.checkpoint(world.successor)  # different session; old source CAS would still pass
    result = world.service.take_over(inherited, world.competitor.session_id)
    assert result.result.reason == "current_checkpoint_changed"
    assert result.fresh_selection_required
    assert world.store.task(world.task_id).holder_session_id == world.successor.session_id
    assert len(world.store.handoffs(world.task_id)) == 1


@pytest.mark.parametrize("already_checkpointed", [False, True])
def test_explicit_historical_choice_still_checks_current_holder_pointer(
    world: World, already_checkpointed: bool
) -> None:
    original = world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    previous = world.checkpoint(world.successor) if already_checkpointed else None
    explicit = world.service.select(world.task_id, original.checkpoint_id)
    assert explicit.holder_tip == previous
    world.checkpoint(world.successor)
    before = world.store.task(world.task_id)
    result = world.service.take_over(explicit, world.competitor.session_id)
    assert result.result.reason == "current_checkpoint_changed"
    assert result.fresh_selection_required
    assert result.refreshed_selection is None
    assert world.store.task(world.task_id) == before


def test_normal_third_holder_history_is_not_uncertain(world: World) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    world.checkpoint(world.successor)
    third = world.store.open_session(
        world.task_id,
        "manual",
        "unknown",
        "opened-after-first-handoff",
        world.source.worktree_id,
        None,
        None,
    )
    assert world.service.take_over(world.service.select(world.task_id), third.session_id).result.ok
    first = world.checkpoint(third)
    latest = world.checkpoint(third)
    selection = world.service.select(world.task_id)
    assert selection.source_tip == latest
    assert selection.holder_tip == latest
    assert selection.uncertain_activity == ()
    assert selection.post_handoff_activity == ()
    assert not selection.source_tip_is_uncertain
    assert first not in selection.uncertain_activity


def test_legacy_ownership_remains_unknown(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    checkpoint = world.checkpoint()
    read = world.store.checkpoints

    def legacy(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        return [
            replace(c, holder_generation_at_commit=None, holder_session_id_at_commit=None)
            for c in read(session_id, after_seq)
        ]

    monkeypatch.setattr(world.store, "checkpoints", legacy)
    selected = world.service.select(world.task_id)
    assert selected.uncertain_activity[0].checkpoint_id == checkpoint.checkpoint_id
    assert selected.source_tip_is_uncertain
    assert selected.post_handoff_activity == ()


def test_refresh_read_failure_preserves_original_result(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.checkpoint()
    selected = world.service.select(world.task_id)
    world.checkpoint()

    def unavailable(task_id: str, checkpoint_id: str | None = None) -> NoReturn:
        raise NotFoundError("retained checkpoint missing")

    monkeypatch.setattr(world.service, "select", unavailable)
    result = world.service.take_over(selected, world.successor.session_id)
    assert result.result.reason == "tip_advanced"
    assert result.refresh_error == "retained checkpoint missing"
    assert result.fresh_selection_required
    assert world.store.handoffs(world.task_id) == []


def test_different_holder_advance_during_tip_refresh_does_not_refresh_pointer(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    selected = world.service.select(world.task_id, original.checkpoint_id)
    world.checkpoint()
    take = world.store.take_over

    def advance_after_failure(request: TakeoverRequest) -> TakeoverResult:
        result = take(request)
        if result.reason == "tip_advanced":
            world.checkpoint(world.successor)
        return result

    monkeypatch.setattr(world.store, "take_over", advance_after_failure)
    outcome = world.service.take_over(selected, world.competitor.session_id)
    assert outcome.fresh_selection_required
    assert outcome.refreshed_selection is None
    assert world.store.task(world.task_id).holder_session_id == world.successor.session_id


def test_successor_capture_before_takeover_is_not_late(world: World) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    world.checkpoint(world.successor)
    pre_takeover = world.checkpoint(world.competitor)  # destination's start capture
    assert world.service.take_over(
        world.service.select(world.task_id), world.competitor.session_id
    ).result.ok
    world.checkpoint(world.competitor)
    selection = world.service.select(world.task_id)
    assert pre_takeover not in selection.post_handoff_activity
    assert pre_takeover not in selection.uncertain_activity
    assert pre_takeover in selection.other_non_holder_activity


def test_displaced_holders_remain_late_across_chained_handoffs(world: World) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    world.checkpoint(world.successor)
    assert world.service.take_over(
        world.service.select(world.task_id), world.competitor.session_id
    ).result.ok
    late_initial = world.checkpoint()  # held generation 0
    late_second = world.checkpoint(world.successor)  # held generation 1
    selection = world.service.select(world.task_id)
    assert selection.post_handoff_activity == tuple(
        sorted((late_initial, late_second), key=lambda c: (c.session_id, c.seq))
    )
    assert selection.other_non_holder_activity == ()


def test_unrecorded_initial_holder_keeps_unknown_captures_uncertain(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every generation-0 checkpoint is legacy, so nothing names the gen-0 holder.
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    unknown = world.checkpoint()  # A could be the displaced generation-0 holder
    read = world.store.checkpoints

    def legacy_generation_zero(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        return [
            replace(c, holder_generation_at_commit=None, holder_session_id_at_commit=None)
            if c.holder_generation_at_commit == 0
            else c
            for c in read(session_id, after_seq)
        ]

    monkeypatch.setattr(world.store, "checkpoints", legacy_generation_zero)
    selection = world.service.select(world.task_id)
    assert unknown in selection.uncertain_activity
    assert unknown not in selection.post_handoff_activity
    assert unknown not in selection.other_non_holder_activity


def test_holder_tip_ignores_previous_tenure_after_reacquisition(world: World) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    late = world.checkpoint()
    world.checkpoint(world.successor)
    assert world.service.take_over(
        world.service.select(world.task_id), world.source.session_id
    ).result.ok
    selection = world.service.select(world.task_id)
    assert late in selection.post_handoff_activity
    assert selection.holder_session_id == world.source.session_id
    assert selection.holder_tip is None
    current = world.checkpoint()
    assert world.service.select(world.task_id).holder_tip == current


def _strip_ownership(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    """Simulate an upgraded v1 store: every checkpoint has NULL attribution."""
    read = world.store.checkpoints

    def legacy(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        return [
            replace(c, holder_generation_at_commit=None, holder_session_id_at_commit=None)
            for c in read(session_id, after_seq)
        ]

    monkeypatch.setattr(world.store, "checkpoints", legacy)


def test_legacy_holder_pointer_is_shown_for_explicit_historical_selection(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    historical = world.checkpoint(world.successor)  # B: non-holder history
    current = world.checkpoint()  # A: the holder's current checkpoint
    _strip_ownership(world, monkeypatch)
    selection = world.service.select(world.task_id, historical.checkpoint_id)
    assert selection.holder_session_id == world.source.session_id
    assert selection.holder_tip is not None
    assert selection.holder_tip.checkpoint_id == current.checkpoint_id
    # Classification stays uncertain: the fallback proves tenure, not lateness.
    assert {c.checkpoint_id for c in selection.uncertain_activity} == {
        historical.checkpoint_id,
        current.checkpoint_id,
    }
    assert selection.post_handoff_activity == ()
    # The atomic pointer check still guards the superseded holder work.
    world.checkpoint()
    outcome = world.service.take_over(selection, world.competitor.session_id)
    assert outcome.result.reason == "current_checkpoint_changed"
    assert world.store.handoffs(world.task_id) == []


def test_legacy_inherited_pointer_does_not_become_new_holder_tip(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.checkpoint()
    assert world.service.take_over(
        world.service.select(world.task_id), world.successor.session_id
    ).result.ok
    _strip_ownership(world, monkeypatch)
    # The pointer names A's checkpoint, but B holds: it is not B's work.
    selection = world.service.select(world.task_id)
    assert selection.holder_session_id == world.successor.session_id
    assert selection.holder_tip is None
