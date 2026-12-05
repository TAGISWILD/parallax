"""Read-only handoff assembly. Delivery consent belongs to S04, not this module."""

from __future__ import annotations

from contextlib import suppress
from dataclasses import dataclass

from parallax.contracts import clock
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.records import (
    CLOSED_TASK_STATES,
    ActionOutcome,
    CaptureGap,
    Checkpoint,
    Coverage,
    PlanSnapshot,
    RequestUpdate,
    Task,
    WorktreeObservation,
)
from parallax.contracts.store import (
    InvalidRecordError,
    LedgerStore,
    NotFoundError,
    weakest_coverage,
)
from parallax.handoff.compare import ComparisonReport, compare
from parallax.handoff.resume import Selection


@dataclass(frozen=True, slots=True)
class RecordedAction:
    checkpoint_id: str
    checkpoint_seq: int
    session_id: str
    observation_id: str | None
    action: ActionOutcome


@dataclass(frozen=True, slots=True)
class HandoffPacket:
    task: Task
    selection: Selection
    requests: tuple[RequestUpdate, ...]
    actions: tuple[RecordedAction, ...]
    lineage_complete: bool
    plan: PlanSnapshot | None
    plan_checkpoint_id: str | None
    comparison: ComparisonReport
    source_capture: tuple[str, str] | None
    destination_capture: tuple[str, str] | None
    coverage: Coverage
    session_coverage: Coverage
    gaps: tuple[CaptureGap, ...]
    capability_limits: tuple[str, ...]
    last_event_at: str | None
    last_checkpoint_at: str | None
    generated_at: str
    checkpoint_age_seconds: int | None
    plan_age_seconds: int | None
    labels: tuple[str, ...]


def _age(at: str, now: str) -> int | None:
    try:
        elapsed = (clock.parse_time(now) - clock.parse_time(at)).total_seconds()
        return int(elapsed) if elapsed >= 0 else None
    except ValueError:
        return None


class PacketBuilder:
    def __init__(self, store: LedgerStore) -> None:
        self.store = store

    def _history(self, checkpoint: Checkpoint, task_id: str) -> tuple[tuple[Checkpoint, ...], bool]:
        """Follow selected handoff ancestry, never unrelated parallel sessions."""
        handoffs = {h.resulting_generation: h for h in self.store.handoffs(task_id)}
        segments: list[list[Checkpoint]] = []
        seen: set[str] = set()
        complete = True
        while checkpoint.checkpoint_id not in seen:
            seen.add(checkpoint.checkpoint_id)
            session = self.store.session(checkpoint.session_id)
            if session.task_id != task_id:
                raise InvalidRecordError("handoff ancestor belongs to a different task")
            chain = sorted(self.store.checkpoints(session.session_id), key=lambda c: c.seq)
            generation = checkpoint.holder_generation_at_commit
            # A session may explore before takeover, write late, or hold several
            # tenures. Only the selected tenure belongs to this ancestry segment.
            if (
                generation is not None
                and checkpoint.holder_session_id_at_commit == session.session_id
            ):
                segments.append(
                    [
                        c
                        for c in chain
                        if c.seq <= checkpoint.seq
                        and c.holder_generation_at_commit == generation
                        and c.holder_session_id_at_commit == session.session_id
                    ]
                )
            else:
                # Legacy/non-holder evidence has no provable tenure boundary.
                segments.append([c for c in chain if c.seq <= checkpoint.seq])
            if generation is None or checkpoint.holder_session_id_at_commit != session.session_id:
                complete = False
                break
            if generation == 0:
                break
            handoff = handoffs.get(generation)
            if handoff is None or handoff.successor_session_id != session.session_id:
                complete = False
                break
            parent = next(
                (
                    c
                    for c in self.store.checkpoints(handoff.source_session_id)
                    if c.checkpoint_id == handoff.selected_checkpoint_id
                ),
                None,
            )
            if parent is None or parent.checkpoint_id in seen:
                complete = False
                break
            checkpoint = parent
        unique = {c.checkpoint_id: c for segment in reversed(segments) for c in segment}
        return tuple(unique.values()), complete

    def build(
        self,
        selection: Selection,
        destination: WorktreeObservation | None,
        *,
        manifest: CapabilityManifest | None = None,
    ) -> HandoffPacket:
        task = self.store.task(selection.task_id)
        session = self.store.session(selection.source_session.session_id)
        if session.task_id != task.task_id or session != selection.source_session:
            raise InvalidRecordError("selection source does not match the registered task session")
        chain = sorted(self.store.checkpoints(session.session_id), key=lambda c: c.seq)
        checkpoint = next(
            (c for c in chain if c.checkpoint_id == selection.selected_checkpoint.checkpoint_id),
            None,
        )
        if checkpoint is None:
            raise NotFoundError("selected checkpoint is no longer available")
        if checkpoint != selection.selected_checkpoint:
            raise InvalidRecordError("selected checkpoint changed despite immutability")
        requests = tuple(sorted(self.store.requests(task.task_id), key=lambda r: r.seq))
        if not any(r.seq == checkpoint.request_seq for r in requests):
            raise NotFoundError("selected checkpoint request revision is unavailable")
        source = None
        if checkpoint.observation_id is not None:
            # Lost observations remain visible as unknown evidence.
            with suppress(NotFoundError):
                source = self.store.observation(checkpoint.observation_id)
        if source is not None and source.worktree_id != session.worktree_id:
            raise InvalidRecordError("source observation belongs to a different worktree")
        if destination is not None:
            worktree = self.store.worktree(destination.worktree_id)
            if worktree.repo_id != task.repo_id:
                raise InvalidRecordError("destination worktree belongs to a different repository")
        comparison = compare(source, destination)
        history, lineage_complete = self._history(checkpoint, task.task_id)
        plan_checkpoint = next((c for c in reversed(history) if c.plan is not None), None)
        plan = plan_checkpoint.plan if plan_checkpoint else None
        coverage, last_event, last_checkpoint = self.store.coverage(session.session_id)
        lineage_sessions = tuple(dict.fromkeys(c.session_id for c in history))
        # Current session-wide loss may be discovered after the selected boundary.
        # Without event-range proof, conservatively retain it for every ancestor.
        effective = weakest_coverage(
            checkpoint.coverage,
            coverage,
            *(c.coverage for c in history),
            *(self.store.coverage(sid)[0] for sid in lineage_sessions),
        )
        limits = ["Coverage concerns adapter-observable events only; file authorship is unknown."]
        inherited = [c for c in history if c.session_id != session.session_id]
        if inherited:
            limits.append(
                "Inherited checkpoint coverage: "
                + weakest_coverage(*(c.coverage for c in inherited)).value
            )
            inherited_sessions = [self.store.session(c.session_id) for c in inherited]
            if any(
                (s.adapter, s.adapter_version) != (session.adapter, session.adapter_version)
                for s in inherited_sessions
            ):
                effective = weakest_coverage(effective, Coverage.UNKNOWN)
                limits.append(
                    "Inherited adapter versions were not qualified by the source manifest."
                )
        labels: list[str] = []
        if task.state in CLOSED_TASK_STATES:
            labels.append("task_closed")
        if manifest is None:
            labels.append("unqualified_adapter")
            limits.append("Adapter version unqualified; signal availability is unknown.")
            effective = weakest_coverage(effective, Coverage.UNKNOWN)
        else:
            if (manifest.adapter, manifest.version) != (session.adapter, session.adapter_version):
                raise InvalidRecordError("capability manifest does not match the pinned session")
            limits.extend(manifest.known_omissions)
            if (
                not manifest.can_be_contiguous
                or manifest.ordering != "ordered"
                or manifest.session_identity != "stable"
            ):
                limits.append("Stable, ordered event coverage is not qualified.")
                effective = weakest_coverage(effective, Coverage.UNKNOWN)
        if effective is Coverage.UNKNOWN:
            labels.append("unknown_completeness")
        elif effective is Coverage.KNOWN_LOSS:
            labels.append("known_capture_loss")
        if comparison.has_unknowns or comparison.has_changes:
            labels.append("incomplete_handoff")
        if not lineage_complete:
            labels.append("lineage_unknown")
            if "incomplete_handoff" not in labels:
                labels.append("incomplete_handoff")
        if (
            task.holder_generation != selection.holder_generation
            or task.current_checkpoint_id != selection.expected_current_checkpoint_id
            or chain[-1].checkpoint_id != selection.expected_source_tip
        ):
            labels.append("selection_changed")
        if any(r.seq > checkpoint.request_seq for r in requests):
            labels.append("newer_requests")
        if checkpoint.checkpoint_id != selection.source_tip.checkpoint_id:
            labels.append("historical_checkpoint")
        generated = clock.now()
        return HandoffPacket(
            task,
            selection,
            requests,
            tuple(
                RecordedAction(c.checkpoint_id, c.seq, c.session_id, c.observation_id, a)
                for c in history
                for a in c.actions
            ),
            lineage_complete,
            plan,
            plan_checkpoint.checkpoint_id if plan_checkpoint else None,
            comparison,
            (source.started_at, source.ended_at) if source else None,
            (destination.started_at, destination.ended_at) if destination else None,
            effective,
            coverage,
            tuple(g for sid in lineage_sessions for g in self.store.gaps(sid)),
            tuple(limits),
            last_event,
            last_checkpoint,
            generated,
            _age(checkpoint.committed_at, generated),
            _age(plan.captured_at, generated) if plan else None,
            tuple(labels),
        )
