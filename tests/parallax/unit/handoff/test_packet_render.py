from __future__ import annotations

import itertools
import json
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import timedelta
from pathlib import Path

import pytest

from parallax.capture.checkpoints import build_draft
from parallax.contracts import clock, ids
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.digest import sha256_hex
from parallax.contracts.records import (
    ActionOutcome,
    CapturedEvent,
    CaptureGap,
    Checkpoint,
    Coverage,
    EventKind,
    FsStability,
    Outcome,
    PlanSnapshot,
    RequestKind,
    Session,
    TaskState,
    TestRun,
    WorktreeObservation,
)
from parallax.contracts.store import (
    InMemoryLedgerStore,
    InvalidRecordError,
    LedgerStore,
    NotFoundError,
)
from parallax.handoff.packet import HandoffPacket, PacketBuilder
from parallax.handoff.render import FRAMING, RenderBudgetError, render
from parallax.handoff.resume import ResumeService, Selection


@dataclass
class World:
    store: LedgerStore
    selection: Selection
    source: WorktreeObservation
    destination: WorktreeObservation
    manifest: CapabilityManifest

    def build(self) -> HandoffPacket:
        return PacketBuilder(self.store).build(
            self.selection, self.destination, manifest=self.manifest
        )


def make_world(store: LedgerStore | None = None) -> World:
    store = store or InMemoryLedgerStore()
    repo = store.register_repo("/fixture/.git", "fixture")
    wt = store.register_worktree(repo.repo_id, "/fixture", False)
    task, _ = store.start_task(repo.repo_id, "Fix the login redirect")
    session = store.open_session(
        task.task_id, "fixture", "1", None, wt.worktree_id, "main", "head1"
    )
    store.ingest(
        CapturedEvent(
            session.session_id,
            EventKind.TOOL_COMPLETED,
            "event-1",
            None,
            clock.now(),
            {"tool": "test"},
        )
    )
    source = WorktreeObservation(
        ids.new_id(),
        wt.worktree_id,
        clock.now(),
        clock.now(),
        "head1",
        "head1",
        sha256_hex("index"),
        sha256_hex("working"),
        (),
        FsStability.STABLE,
        0,
    )
    store.save_observation(source)
    test = TestRun(
        sha256_hex("pytest -x tests/test_login.py"),
        "pytest",
        "tests/test_login.py",
        "fixture environment",
        Outcome.FAILED,
        1,
        source.observation_id,
    )
    draft = Checkpoint(
        "",
        session.session_id,
        0,
        "event-1",
        "event-1",
        1,
        PlanSnapshot(
            "explicit_cli", clock.now(), (("pending", "Repair redirect; rerun the failing test"),)
        ),
        (ActionOutcome(EventKind.COMMAND_FINISHED, "pytest", Outcome.FAILED, test),),
        Coverage.CONTIGUOUS,
        source.observation_id,
        "",
    )
    store.commit_checkpoint(draft)
    destination = replace(
        source, observation_id=ids.new_id(), started_at=clock.now(), ended_at=clock.now()
    )
    manifest = CapabilityManifest(
        "fixture",
        "1",
        {EventKind.TOOL_COMPLETED: "yes"},
        "stable",
        "ids",
        "ordered",
        ("Edits outside adapter tools are not observed.",),
        {},
        None,
        "unknown",
        (),
    )
    return World(store, ResumeService(store).select(task.task_id), source, destination, manifest)


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch, ledger_factory: Callable[[], LedgerStore]) -> World:
    sequence = itertools.count(1)
    monkeypatch.setattr(ids, "new_id", lambda: f"00000000-0000-7000-8000-{next(sequence):012x}")
    return make_world(ledger_factory())


def scenario(world: World, incomplete: bool, unknown: bool) -> HandoffPacket:
    if unknown:
        world.store.ingest(
            CapturedEvent(
                world.selection.source_session.session_id,
                EventKind.TOOL_COMPLETED,
                None,
                None,
                clock.now(),
                {"tool": "unknown"},
            )
        )
    destination = (
        replace(world.destination, stability=FsStability.UNAVAILABLE)
        if incomplete
        else world.destination
    )
    return PacketBuilder(world.store).build(world.selection, destination, manifest=world.manifest)


@pytest.mark.parametrize("incomplete", [False, True])
@pytest.mark.parametrize("unknown", [False, True])
def test_label_combinations_match_golden_files(
    world: World, incomplete: bool, unknown: bool
) -> None:
    packet = scenario(world, incomplete, unknown)
    assert ("incomplete_handoff" in packet.labels) == incomplete
    assert ("unknown_completeness" in packet.labels) == unknown
    name = (
        f"{'incomplete' if incomplete else 'matching'}-{'unknown' if unknown else 'contiguous'}.md"
    )
    expected = Path(__file__).with_name("golden") / name
    assert render(packet, 100_000).text == expected.read_text()


def test_builder_is_read_only_and_keeps_source_test_snapshot(world: World) -> None:
    before = world.store.task(world.selection.task_id)
    packet = world.build()
    assert world.store.task(before.task_id) == before
    assert world.store.handoffs(before.task_id) == []
    text = render(packet, 100_000).text
    assert "test = failed" in text
    assert f'result snapshot `"{world.source.observation_id}"`' in text
    assert (
        world.destination.observation_id
        not in text.split("result snapshot", 1)[1].split("\n", 1)[0]
    )
    assert text.index("Checkout comparison") < text.index("Next proposed step")


def test_withheld_and_later_requests_keep_their_revision_boundaries(world: World) -> None:
    task_id = world.selection.task_id
    world.store.append_request(task_id, RequestKind.AMENDMENT, None)
    draft = replace(
        world.selection.selected_checkpoint, checkpoint_id="", request_seq=2, actions=()
    )
    world.store.commit_checkpoint(draft)
    selected = ResumeService(world.store).select(task_id)
    world.store.append_request(task_id, RequestKind.AMENDMENT, "Also cover Windows")
    packet = PacketBuilder(world.store).build(selected, world.destination, manifest=world.manifest)
    text = render(packet, 100_000).text
    assert "Request revision 2 at checkpoint: [withheld]" in text
    assert "Requests after the selected checkpoint" in text
    assert "Also cover Windows" in text
    assert "newer_requests" in packet.labels
    assert "test = failed" in text  # the previous checkpoint's failure remains


def test_historical_selection_excludes_future_action_results(world: World) -> None:
    old = world.selection.selected_checkpoint
    original_test = old.actions[0].test
    assert original_test is not None
    passed = replace(original_test, outcome=Outcome.OK, exit_code=0)
    world.store.commit_checkpoint(
        replace(
            old,
            checkpoint_id="",
            actions=(replace(old.actions[0], test=passed, outcome=Outcome.OK),),
        )
    )
    historical = ResumeService(world.store).select(world.selection.task_id, old.checkpoint_id)
    packet = PacketBuilder(world.store).build(
        historical, world.destination, manifest=world.manifest
    )
    text = render(packet, 100_000).text
    assert "historical_checkpoint" in packet.labels
    assert "test = failed" in text and "test = ok" not in text


def test_missing_source_observation_is_incomplete_not_clean(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing(observation_id: str) -> WorktreeObservation:
        raise NotFoundError("lost observation")

    monkeypatch.setattr(world.store, "observation", missing)
    packet = world.build()
    assert packet.source_capture is None
    assert "incomplete_handoff" in packet.labels
    assert packet.comparison.has_unknowns


def test_foreign_repository_destination_is_rejected(world: World) -> None:
    repo = world.store.register_repo("/other/.git", "other")
    wt = world.store.register_worktree(repo.repo_id, "/other", False)
    with pytest.raises(InvalidRecordError, match="different repository"):
        PacketBuilder(world.store).build(
            world.selection, replace(world.destination, worktree_id=wt.worktree_id)
        )


def test_unqualified_or_wrong_adapter_cannot_claim_qualified_coverage(world: World) -> None:
    packet = PacketBuilder(world.store).build(world.selection, world.destination)
    assert packet.coverage is Coverage.UNKNOWN
    assert "unqualified_adapter" in packet.labels
    with pytest.raises(InvalidRecordError, match="manifest does not match"):
        PacketBuilder(world.store).build(
            world.selection, world.destination, manifest=replace(world.manifest, version="wrong")
        )


def test_gap_and_last_seen_are_current_session_metadata(world: World) -> None:
    world.store.record_gap(
        CaptureGap(
            ids.new_id(),
            world.selection.source_session.session_id,
            "event-1",
            "event-3",
            "event range lost",
            clock.now(),
        )
    )
    packet = world.build()
    assert packet.coverage is Coverage.KNOWN_LOSS
    assert "known_capture_loss" in packet.labels
    text = render(packet, 100_000).text
    assert "event range lost" in text
    assert packet.last_checkpoint_at == world.selection.selected_checkpoint.committed_at


def test_ages_are_from_recorded_times_not_render_time(
    world: World, fake_clock: clock.FakeClock
) -> None:
    fake_clock.advance(timedelta(seconds=10))
    packet = world.build()
    assert packet.checkpoint_age_seconds is not None and packet.checkpoint_age_seconds >= 10
    assert packet.plan_age_seconds is not None and packet.plan_age_seconds >= 10
    assert render(packet, 100_000).text == render(packet, 100_000).text


def test_selection_change_and_closed_task_are_explicit(world: World) -> None:
    world.store.commit_checkpoint(
        replace(world.selection.selected_checkpoint, checkpoint_id="", actions=())
    )
    packet = world.build()
    assert "selection_changed" in packet.labels
    assert "Start a fresh selection" in render(packet, 100_000).text
    world.store.set_task_state(world.selection.task_id, TaskState.COMPLETED)
    assert "Task is closed; inspect history only." in render(world.build(), 100_000).text


@pytest.mark.parametrize(
    "outcome", [Outcome.FAILED, Outcome.INTERRUPTED, Outcome.NOT_RUN, Outcome.UNKNOWN, Outcome.OK]
)
def test_test_outcomes_are_distinct_and_unknown_snapshot_is_not_inferred(
    world: World, outcome: Outcome
) -> None:
    old = world.selection.selected_checkpoint
    original_test = old.actions[0].test
    assert original_test is not None
    test = replace(original_test, outcome=outcome, observation_id=None)
    world.store.commit_checkpoint(
        replace(
            old, checkpoint_id="", actions=(replace(old.actions[0], test=test, outcome=outcome),)
        )
    )
    packet = PacketBuilder(world.store).build(
        ResumeService(world.store).select(world.selection.task_id),
        world.destination,
        manifest=world.manifest,
    )
    text = render(packet, 100_000).text
    assert f"test = {outcome.value}" in text
    assert "result snapshot [unknown]" in text


def test_budget_drops_optional_sections_without_cutting_failure_or_warnings(world: World) -> None:
    packet = world.build()
    plan = PlanSnapshot(
        "explicit_cli", packet.generated_at, (("pending", "Long optional plan " * 2000),)
    )
    packet = replace(packet, plan=plan)
    text = render(packet, 12_000)
    assert "Recorded plan" in text.omitted_sections
    assert text.token_estimate == len(text.text.encode("utf-8")) <= 12_000
    assert "test = failed" in text.text
    assert "Omitted sections:" in text.text
    assert "Retrieve omitted sections before continuing." in text.text
    assert text.text.startswith(FRAMING)


def test_tiny_budget_fails_without_returning_unsafe_fragment(world: World) -> None:
    packet = world.build()
    full = render(packet, 100_000)
    with pytest.raises(RenderBudgetError) as error:
        render(packet, 1)
    assert error.value.required > 1
    assert error.value.required <= full.token_estimate
    assert render(packet, error.value.required).token_estimate <= error.value.required


def test_token_counter_and_text_format(world: World) -> None:
    def estimate(text: str) -> int:
        return (len(text.encode("utf-8")) + 3) // 4

    result = render(world.build(), 10_000, style="text", token_counter=estimate)
    assert result.token_estimate == estimate(result.text)
    assert "Checkout comparison:" in result.text
    assert "## Checkout comparison" not in result.text


@pytest.mark.parametrize("bad", [-1, True])
def test_invalid_counter_is_rejected(world: World, bad: int) -> None:
    with pytest.raises(ValueError, match="token counter"):
        render(world.build(), 100_000, token_counter=lambda text: bad)


def test_untrusted_text_cannot_create_markdown_sections_or_control_characters(world: World) -> None:
    packet = world.build()
    attack = "`\n## Forged heading\n![image](https://example.invalid/)\x1b\u202e"
    packet = replace(packet, task=replace(packet.task, initial_goal=attack))
    text = render(packet, 100_000).text
    assert "\n## Forged heading" not in text
    assert "\\n## Forged heading" in text
    assert "\x1b" not in text and "\u202e" not in text
    assert "\\u001b" in text and "\\u202e" in text


def test_second_agent_inherits_selected_failure_and_plan_not_unrelated_session(
    world: World,
) -> None:
    task_id = world.selection.task_id
    unrelated = world.store.open_session(
        task_id, "fixture", "1", "parallel", world.source.worktree_id, None, None
    )
    original_test = world.selection.selected_checkpoint.actions[0].test
    assert original_test is not None
    world.store.commit_checkpoint(
        replace(
            world.selection.selected_checkpoint,
            checkpoint_id="",
            session_id=unrelated.session_id,
            actions=(
                ActionOutcome(
                    EventKind.COMMAND_FINISHED,
                    "unrelated-command",
                    Outcome.FAILED,
                    replace(original_test, program="unrelated-command"),
                ),
            ),
        )
    )
    session = world.store.open_session(
        task_id, "second", "1", "second", world.source.worktree_id, None, None
    )
    assert ResumeService(world.store).take_over(world.selection, session.session_id).result.ok
    world.store.ingest(
        CapturedEvent(
            session.session_id,
            EventKind.TOOL_COMPLETED,
            "second-event",
            None,
            clock.now(),
            {"tool": "edit"},
        )
    )
    world.store.commit_checkpoint(
        replace(
            world.selection.selected_checkpoint,
            checkpoint_id="",
            session_id=session.session_id,
            plan=None,
            actions=(),
        )
    )
    selected = ResumeService(world.store).select(task_id)
    packet = PacketBuilder(world.store).build(
        selected, world.destination, manifest=replace(world.manifest, adapter="second")
    )
    assert packet.lineage_complete
    assert packet.plan == world.selection.selected_checkpoint.plan
    assert packet.plan_checkpoint_id == world.selection.selected_checkpoint.checkpoint_id
    assert len(packet.actions) == 1
    assert packet.coverage is Coverage.UNKNOWN  # ancestor adapter needs its own qualification
    text = render(packet, 100_000).text
    assert "unrelated-command" not in text
    assert "test = failed" in text
    assert f'result snapshot `"{world.source.observation_id}"`' in text


def test_missing_parent_history_stays_unknown(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    task_id = world.selection.task_id
    session = world.store.open_session(
        task_id, "fixture", "1", "successor", world.source.worktree_id, None, None
    )
    assert ResumeService(world.store).take_over(world.selection, session.session_id).result.ok
    world.store.commit_checkpoint(
        replace(
            world.selection.selected_checkpoint,
            checkpoint_id="",
            session_id=session.session_id,
            plan=None,
            actions=(),
        )
    )
    selected = ResumeService(world.store).select(task_id)
    read = world.store.checkpoints

    def pruned(session_id: str, after_seq: int = 0) -> list[Checkpoint]:
        return (
            []
            if session_id == world.selection.source_session.session_id
            else read(session_id, after_seq)
        )

    monkeypatch.setattr(world.store, "checkpoints", pruned)
    packet = PacketBuilder(world.store).build(selected, world.destination, manifest=world.manifest)
    assert not packet.lineage_complete
    assert "lineage_unknown" in packet.labels
    assert "incomplete_handoff" in packet.labels


def test_cross_session_history_is_deduplicated_after_reacquisition(world: World) -> None:
    task_id = world.selection.task_id
    successor = world.store.open_session(
        task_id, "fixture", "1", "successor", world.source.worktree_id, None, None
    )
    service = ResumeService(world.store)
    assert service.take_over(world.selection, successor.session_id).result.ok
    world.store.commit_checkpoint(
        replace(
            world.selection.selected_checkpoint,
            checkpoint_id="",
            session_id=successor.session_id,
            actions=(),
        )
    )
    assert service.take_over(
        service.select(task_id), world.selection.source_session.session_id
    ).result.ok
    world.store.commit_checkpoint(
        replace(world.selection.selected_checkpoint, checkpoint_id="", actions=())
    )
    packet = PacketBuilder(world.store).build(
        service.select(task_id), world.destination, manifest=world.manifest
    )
    assert packet.lineage_complete
    assert len(packet.actions) == 1


def test_no_result_is_not_a_pass_and_missing_plan_is_explicit(world: World) -> None:
    packet = replace(world.build(), actions=(), plan=None, plan_checkpoint_id=None)
    text = render(packet, 100_000).text
    assert "No test result or failure was captured; this is not a passing verification." in text
    assert "Plan unknown; no explicit plan is available in retained history." in text


def test_future_plan_timestamp_does_not_become_fresh_zero_age(world: World) -> None:
    plan = PlanSnapshot(
        "explicit_cli", "2100-01-01T00:00:00.000Z", (("pending", "Review clock discrepancy"),)
    )
    world.store.commit_checkpoint(
        replace(world.selection.selected_checkpoint, checkpoint_id="", plan=plan, actions=())
    )
    selected = ResumeService(world.store).select(world.selection.task_id)
    packet = PacketBuilder(world.store).build(selected, world.destination, manifest=world.manifest)
    assert packet.plan_age_seconds is None
    assert "age seconds [unknown]" in render(packet, 100_000).text


def test_successor_pre_holder_history_cannot_supply_actions_or_plan(world: World) -> None:
    service = ResumeService(world.store)
    original = world.selection.selected_checkpoint
    successor = world.store.open_session(
        world.selection.task_id, "fixture", "1", "successor", world.source.worktree_id, None, None
    )
    world.store.commit_checkpoint(
        replace(
            original,
            checkpoint_id="",
            session_id=successor.session_id,
            plan=PlanSnapshot("explicit_cli", clock.now(), (("pending", "parallel plan"),)),
            actions=(
                ActionOutcome(EventKind.COMMAND_FINISHED, "parallel command", Outcome.FAILED, None),
            ),
        )
    )
    world.store.ingest(
        CapturedEvent(
            successor.session_id,
            EventKind.TOOL_COMPLETED,
            "successor-event",
            None,
            clock.now(),
            {"tool": "edit"},
        )
    )
    assert service.take_over(world.selection, successor.session_id).result.ok
    world.store.commit_checkpoint(
        replace(
            original,
            checkpoint_id="",
            session_id=successor.session_id,
            plan=None,
            actions=(),
        )
    )
    packet = PacketBuilder(world.store).build(
        service.select(world.selection.task_id), world.destination, manifest=world.manifest
    )
    assert packet.lineage_complete
    assert [a.action.target for a in packet.actions] == ["pytest"]
    assert packet.plan == original.plan
    assert packet.plan_checkpoint_id == original.checkpoint_id


def test_reacquisition_excludes_late_actions_and_plan(world: World) -> None:
    service = ResumeService(world.store)
    original = world.selection.selected_checkpoint
    successor = world.store.open_session(
        world.selection.task_id, "fixture", "1", "successor", world.source.worktree_id, None, None
    )
    world.store.ingest(
        CapturedEvent(
            successor.session_id,
            EventKind.TOOL_COMPLETED,
            "successor-event",
            None,
            clock.now(),
            {"tool": "edit"},
        )
    )
    assert service.take_over(world.selection, successor.session_id).result.ok
    world.store.commit_checkpoint(
        replace(
            original,
            checkpoint_id="",
            plan=PlanSnapshot("explicit_cli", clock.now(), (("pending", "late plan"),)),
            actions=(
                ActionOutcome(EventKind.COMMAND_FINISHED, "late command", Outcome.FAILED, None),
            ),
        )
    )
    middle = world.store.commit_checkpoint(
        replace(
            original,
            checkpoint_id="",
            session_id=successor.session_id,
            actions=(),
            plan=PlanSnapshot("explicit_cli", clock.now(), (("pending", "holder plan"),)),
        )
    )
    assert service.take_over(service.select(world.selection.task_id), original.session_id).result.ok
    world.store.commit_checkpoint(replace(original, checkpoint_id="", plan=None, actions=()))
    packet = PacketBuilder(world.store).build(
        service.select(world.selection.task_id), world.destination, manifest=world.manifest
    )
    assert packet.lineage_complete
    assert [a.action.target for a in packet.actions] == ["pytest"]
    assert packet.plan == middle.plan
    assert packet.plan_checkpoint_id == middle.checkpoint_id


def test_late_discovered_ancestor_gap_downgrades_packet(world: World) -> None:
    service = ResumeService(world.store)
    original = world.selection.selected_checkpoint
    successor = world.store.open_session(
        world.selection.task_id, "fixture", "1", "successor", world.source.worktree_id, None, None
    )
    world.store.ingest(
        CapturedEvent(
            successor.session_id,
            EventKind.TOOL_COMPLETED,
            "successor-event",
            None,
            clock.now(),
            {"tool": "edit"},
        )
    )
    assert service.take_over(world.selection, successor.session_id).result.ok
    world.store.commit_checkpoint(
        replace(
            original,
            checkpoint_id="",
            session_id=successor.session_id,
            actions=(),
            plan=None,
        )
    )
    gap = CaptureGap(
        ids.new_id(), original.session_id, "event-1", "event-2", "ancestor loss", clock.now()
    )
    world.store.record_gap(gap)
    packet = PacketBuilder(world.store).build(
        service.select(world.selection.task_id), world.destination, manifest=world.manifest
    )
    assert packet.coverage is Coverage.KNOWN_LOSS
    assert "known_capture_loss" in packet.labels
    assert packet.gaps == (gap,)
    text = render(packet, 100_000).text
    assert f'Capture gap session `"{original.session_id}"`' in text
    assert "ancestor loss" in text


# --------------------------------------------------- plan provenance (real P1 drafts)


class _P1Task:
    """Two sessions checkpointing through P1's real draft builder."""

    def __init__(self) -> None:
        self.store = InMemoryLedgerStore()
        repo = self.store.register_repo("/p1/.git", "p1")
        wt = self.store.register_worktree(repo.repo_id, "/p1", False)
        task, _ = self.store.start_task(repo.repo_id, "Fix the login redirect")
        self.task_id = task.task_id
        self.a, self.b = (
            self.store.open_session(
                task.task_id, "claude_code", "2", ref, wt.worktree_id, None, None
            )
            for ref in ("p1-a", "p1-b")
        )
        self.service = ResumeService(self.store)
        self._n = itertools.count(1)

    def plan(self, session: Session, text: str, *, at: str | None = None) -> str:
        """Record a plan event; returns its observed time. ``at`` reuses a time."""
        n = next(self._n)
        observed = at or f"2026-01-01T00:00:{n:02d}.000Z"
        self.store.ingest(
            CapturedEvent(
                session.session_id,
                EventKind.PLAN_UPDATED,
                f"plan-{n}",
                None,
                observed,
                {"plan_items": json.dumps([["pending", text]])},
            )
        )
        return observed

    def checkpoint(self, session: Session) -> Checkpoint:
        return self.store.commit_checkpoint(build_draft(self.store, session, None))

    def hand_to_b(self) -> None:
        assert self.service.take_over(
            self.service.select(self.task_id), self.b.session_id
        ).result.ok

    def packet(self) -> HandoffPacket:
        return PacketBuilder(self.store).build(self.service.select(self.task_id), None)


def _plan_text(packet: HandoffPacket) -> str | None:
    return packet.plan.items[0][1] if packet.plan else None


def test_exploratory_plan_checkpointed_before_takeover_is_not_inherited() -> None:
    world = _P1Task()
    world.plan(world.a, "A's plan")
    world.checkpoint(world.a)
    world.plan(world.b, "B's exploratory plan")
    world.checkpoint(world.b)  # B is not holder yet
    world.hand_to_b()
    first = world.checkpoint(world.b)  # carries B's old plan: P1 copies the latest one
    second = world.checkpoint(world.b)
    assert first.plan is not None and first.plan.items[0][1] == "B's exploratory plan"
    assert second.plan == first.plan
    packet = world.packet()
    assert _plan_text(packet) == "A's plan"
    assert packet.plan_provenance == "established"
    assert packet.lineage_complete
    assert "plan_provenance_unknown" not in packet.labels
    assert "provenance established" in render(packet, 100_000).text


def test_plan_without_a_boundary_checkpoint_is_marked_uncertain() -> None:
    world = _P1Task()
    world.plan(world.a, "A's plan")
    world.checkpoint(world.a)
    world.plan(world.b, "B's plan, before or after takeover")  # no B checkpoint yet
    world.hand_to_b()
    world.checkpoint(world.b)
    packet = world.packet()
    assert _plan_text(packet) == "B's plan, before or after takeover"
    assert packet.plan_provenance == "uncertain"
    assert "plan_provenance_unknown" in packet.labels
    assert "provenance uncertain" in render(packet, 100_000).text


def test_plan_recorded_during_the_holding_period_is_established() -> None:
    world = _P1Task()
    world.plan(world.a, "A's plan")
    world.checkpoint(world.a)
    world.plan(world.b, "B's exploratory plan")
    world.checkpoint(world.b)
    world.hand_to_b()
    world.checkpoint(world.b)
    world.plan(world.b, "B's plan as holder")
    world.checkpoint(world.b)
    packet = world.packet()
    assert _plan_text(packet) == "B's plan as holder"
    assert packet.plan_provenance == "established"
    assert "plan_provenance_unknown" not in packet.labels


def test_later_identical_plan_event_cannot_establish_an_earlier_checkpoint() -> None:
    world = _P1Task()
    world.plan(world.a, "A's plan")
    world.checkpoint(world.a)
    explored = world.plan(world.b, "B's exploratory plan")
    world.checkpoint(world.b)  # B is not holder yet
    world.hand_to_b()
    historical = world.checkpoint(world.b)  # carries the exploratory plan
    # Same content and time, new event ID, recorded after the historical checkpoint.
    world.plan(world.b, "B's exploratory plan", at=explored)
    world.checkpoint(world.b)
    selection = world.service.select(world.task_id, historical.checkpoint_id)
    packet = PacketBuilder(world.store).build(selection, None)
    assert _plan_text(packet) == "A's plan"
    assert packet.plan_provenance == "established"


def test_non_holder_checkpoint_plan_is_never_established() -> None:
    world = _P1Task()
    world.plan(world.a, "A's plan")
    world.checkpoint(world.a)
    world.checkpoint(world.b)  # B explores while A holds generation 0
    world.plan(world.b, "B's exploratory plan")
    explored = world.checkpoint(world.b)
    selection = world.service.select(world.task_id, explored.checkpoint_id)
    packet = PacketBuilder(world.store).build(selection, None)
    assert not packet.lineage_complete
    assert _plan_text(packet) == "B's exploratory plan"
    assert packet.plan_provenance == "uncertain"
    assert "plan_provenance_unknown" in packet.labels
