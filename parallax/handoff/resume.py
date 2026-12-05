"""P2 S01: advisory selection, followed by one atomic version-checked takeover.

Requires the proposed contract v2: both the selected source tip and the task's
current checkpoint are checked under the store's takeover lock. Ownership of a
checkpoint is recorded at commit time, never reconstructed from wall clocks.
"""

from __future__ import annotations

from dataclasses import dataclass

from parallax.contracts.records import Checkpoint, Session, TakeoverRequest
from parallax.contracts.store import (
    InvalidRecordError,
    LedgerStore,
    NotFoundError,
    StoreError,
    TakeoverResult,
)


@dataclass(frozen=True, slots=True)
class Selection:
    task_id: str
    source_session: Session
    selected_checkpoint: Checkpoint
    source_tip: Checkpoint
    expected_source_tip: str
    expected_current_checkpoint_id: str | None
    holder_session_id: str | None
    holder_tip: Checkpoint | None
    holder_generation: int
    # Non-holder captures by a session that held an earlier generation.
    post_handoff_activity: tuple[Checkpoint, ...]
    # Legacy history lacks commit-time ownership, or the generation-0 holder is
    # not recorded by any checkpoint. It may contain normal work.
    uncertain_activity: tuple[Checkpoint, ...]
    # Non-holder captures by sessions that had never held (for example a
    # successor's own capture before it took over). Not late; shown for honesty.
    other_non_holder_activity: tuple[Checkpoint, ...] = ()

    @property
    def source_tip_is_late(self) -> bool:
        return self.source_tip in self.post_handoff_activity

    @property
    def source_tip_is_uncertain(self) -> bool:
        return self.source_tip in self.uncertain_activity


@dataclass(frozen=True, slots=True)
class TakeoverOutcome:
    result: TakeoverResult
    refreshed_selection: Selection | None = None
    refresh_error: str | None = None

    @property
    def fresh_selection_required(self) -> bool:
        return self.result.reason in {"generation_changed", "current_checkpoint_changed"} or (
            self.result.reason == "tip_advanced" and self.refreshed_selection is None
        )


class ResumeService:
    def __init__(self, store: LedgerStore) -> None:
        self.store = store

    def select(self, task_id: str, checkpoint_id: str | None = None) -> Selection:
        """Select the task pointer or an explicit historical checkpoint.

        Reads may race: the store must validate the original generation, pointer
        and source tip atomically. Never choose the newest checkpoint across all
        sessions; it could be non-holder work.
        """
        task = self.store.task(task_id)
        sessions = self.store.sessions(task_id)
        chains = {
            s.session_id: sorted(self.store.checkpoints(s.session_id), key=lambda c: c.seq)
            for s in sessions
        }
        wanted = checkpoint_id if checkpoint_id is not None else task.current_checkpoint_id
        if wanted is None:
            raise InvalidRecordError("task has no current checkpoint; capture one before resume")
        found = next(
            ((s, c) for s in sessions for c in chains[s.session_id] if c.checkpoint_id == wanted),
            None,
        )
        if found is None:
            raise NotFoundError("selected checkpoint is missing or does not belong to this task")
        source, selected = found
        # Read handoffs after chains: a checkpoint attributed to generation g
        # implies every handoff up to g already exists, and handoffs are append-only.
        held_from = {
            h.resulting_generation: h.successor_session_id for h in self.store.handoffs(task_id)
        }
        initial_holders = {
            c.holder_session_id_at_commit
            for chain in chains.values()
            for c in chain
            if c.holder_generation_at_commit == 0
        }
        if len(initial_holders) > 1:
            raise InvalidRecordError("checkpoints disagree on the generation-0 holder")
        initial_holder = next(iter(initial_holders), None)
        late: list[Checkpoint] = []
        uncertain: list[Checkpoint] = []
        other: list[Checkpoint] = []
        for chain in chains.values():
            for checkpoint in chain:
                generation = checkpoint.holder_generation_at_commit
                holder = checkpoint.holder_session_id_at_commit
                if generation is None or holder is None:
                    uncertain.append(checkpoint)
                    continue
                if checkpoint.session_id == holder:
                    continue  # normal holder work, including after reacquisition
                session_id = checkpoint.session_id
                # Late only if this session held an earlier generation. Capture by
                # a session that never held (e.g. a successor before its takeover)
                # is not late. Not proof of file authorship either way.
                if session_id == initial_holder or any(
                    held_from.get(g) == session_id for g in range(1, generation)
                ):
                    late.append(checkpoint)
                elif generation > 0 and initial_holder is None:
                    uncertain.append(checkpoint)  # may be the unrecorded gen-0 holder
                else:
                    other.append(checkpoint)
        # Only the holder's current tenure counts; an earlier tenure or its late
        # captures must not be shown as what a takeover would supersede.
        # A pointer inside the holder's own chain also proves current tenure, even
        # with legacy (NULL) attribution: a takeover always points at a checkpoint
        # of its source, and the source is never the successor, so only the
        # holder's own commits can move the pointer into the holder's chain.
        holder_chain = [
            c
            for c in chains.get(task.holder_session_id or "", [])
            if (
                c.holder_session_id_at_commit == task.holder_session_id
                and c.holder_generation_at_commit == task.holder_generation
            )
            or c.checkpoint_id == task.current_checkpoint_id
        ]
        return Selection(
            task_id=task_id,
            source_session=source,
            selected_checkpoint=selected,
            source_tip=chains[source.session_id][-1],
            expected_source_tip=(
                selected.checkpoint_id
                if selected.checkpoint_id == task.current_checkpoint_id
                and source.session_id == task.holder_session_id
                else chains[source.session_id][-1].checkpoint_id
            ),
            expected_current_checkpoint_id=task.current_checkpoint_id,
            holder_session_id=task.holder_session_id,
            holder_tip=holder_chain[-1] if holder_chain else None,
            holder_generation=task.holder_generation,
            post_handoff_activity=tuple(sorted(late, key=lambda c: (c.session_id, c.seq))),
            uncertain_activity=tuple(sorted(uncertain, key=lambda c: (c.session_id, c.seq))),
            other_non_holder_activity=tuple(sorted(other, key=lambda c: (c.session_id, c.seq))),
        )

    def take_over(self, selection: Selection, successor_session_id: str) -> TakeoverOutcome:
        """Attempt exactly once. A failed read refresh never hides the store result."""
        result = self.store.take_over(
            TakeoverRequest(
                task_id=selection.task_id,
                source_session_id=selection.source_session.session_id,
                selected_checkpoint_id=selection.selected_checkpoint.checkpoint_id,
                expected_source_tip=selection.expected_source_tip,
                expected_generation=selection.holder_generation,
                successor_session_id=successor_session_id,
                expected_current_checkpoint_id=selection.expected_current_checkpoint_id,
            )
        )
        if result.reason != "tip_advanced":
            return TakeoverOutcome(result)
        try:
            candidate = self.select(selection.task_id, selection.selected_checkpoint.checkpoint_id)
        except StoreError as error:
            return TakeoverOutcome(result, refresh_error=str(error))
        same_pointer = (
            candidate.expected_current_checkpoint_id == selection.expected_current_checkpoint_id
        )
        holder_was_source = selection.source_session.session_id == selection.holder_session_id
        if candidate.holder_generation != selection.holder_generation or not (
            same_pointer or holder_was_source
        ):
            return TakeoverOutcome(result)
        # A source-holder advance is exactly the failed check explained by this
        # refresh. A different holder advancing requires a wholly fresh selection.
        return TakeoverOutcome(result, candidate)
