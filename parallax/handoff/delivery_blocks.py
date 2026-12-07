"""Explicit packet projection; adding a payload class requires a named approval.

These blocks are still private, unsanitized data. Only delivery.deliver may
authorize/filter them. No rendering or dataclass-wide serialization is used.
"""

from __future__ import annotations

import json

from parallax.contracts.records import Outcome
from parallax.handoff.delivery import DeliveryBlock, Field
from parallax.handoff.packet import HandoffPacket


def packet_blocks(packet: HandoffPacket) -> tuple[DeliveryBlock, ...]:
    def block(
        field: Field, data: object, *, paths: tuple[str, ...] = (), required: bool = False
    ) -> DeliveryBlock:
        return DeliveryBlock(
            field, json.dumps(data, ensure_ascii=False, sort_keys=True), paths, required
        )

    selection = packet.selection
    cp = selection.selected_checkpoint
    blocks = [
        block(Field.TASK, {"id": packet.task.task_id, "state": packet.task.state.value}),
        block(
            Field.CHECKPOINT,
            {
                "id": cp.checkpoint_id,
                "seq": cp.seq,
                "request_seq": cp.request_seq,
                "source_session": cp.session_id,
                "source_tip": selection.source_tip.checkpoint_id,
                "holder": packet.task.holder_session_id,
                "generation": packet.task.holder_generation,
                "current_pointer": packet.task.current_checkpoint_id,
                "expected_pointer": selection.expected_current_checkpoint_id,
                "captured_at": cp.committed_at,
                "age_seconds": packet.checkpoint_age_seconds,
            },
            required=True,
        ),
        block(Field.GOAL, packet.task.initial_goal),
        block(Field.LABELS, packet.labels, required=True),
        block(
            Field.CAPTURE,
            {
                "coverage": packet.coverage.value,
                "session_coverage": packet.session_coverage.value,
                "checkpoint_coverage": cp.coverage.value,
                "lineage_complete": packet.lineage_complete,
                "last_event": packet.last_event_at,
                "last_checkpoint": packet.last_checkpoint_at,
                "capability_limits": packet.capability_limits,
                "gaps": [
                    {
                        "session": g.session_id,
                        "reason": g.reason,
                        "from": g.from_ref,
                        "to": g.to_ref,
                        "recorded_at": g.recorded_at,
                    }
                    for g in packet.gaps
                ],
            },
            required=True,
        ),
        block(
            Field.COMPARISON,
            {
                "head": packet.comparison.head.value,
                "index": packet.comparison.index_fingerprint.value,
                "working": packet.comparison.working_fingerprint.value,
                "source_observation": packet.comparison.source_observation_id,
                "destination_observation": packet.comparison.destination_observation_id,
                "source_capture": packet.source_capture,
                "destination_capture": packet.destination_capture,
                "has_changes": packet.comparison.has_changes,
                "has_unknowns": packet.comparison.has_unknowns,
                "limitations": packet.comparison.limitations,
            },
        ),
    ]
    blocks.extend(
        block(Field.REQUESTS, {"seq": r.seq, "kind": r.kind.value, "text": r.text}, required=True)
        for r in packet.requests
    )
    if packet.plan is not None:
        blocks.append(
            block(
                Field.PLAN,
                {
                    "checkpoint": packet.plan_checkpoint_id,
                    # Travels with the plan: approving PLAN must not require
                    # LABELS to learn that the plan may predate the takeover.
                    "provenance": packet.plan_provenance or "uncertain",
                    "source": packet.plan.source,
                    "captured_at": packet.plan.captured_at,
                    "age_seconds": packet.plan_age_seconds,
                    "items": packet.plan.items,
                },
            )
        )
    for record in packet.actions:
        action = record.action
        data: dict[str, object] = {
            "session": record.session_id,
            "checkpoint": record.checkpoint_id,
            "kind": action.kind.value,
            "outcome": action.outcome.value,
            "target": action.target,
        }
        paths = tuple(p for p in (action.target, action.test.scope if action.test else None) if p)
        if action.test is not None:
            test = action.test
            data["test"] = {
                "outcome": test.outcome.value,
                "command_digest": test.command_digest,
                "program": test.program,
                "scope": test.scope,
                "environment": test.environment_summary,
                "observation": test.observation_id,
                "exit_code": test.exit_code,
            }
            blocks.append(block(Field.TESTS, data, paths=paths, required=True))
        else:
            data["observation"] = record.observation_id
            blocks.append(
                block(
                    Field.ACTIONS,
                    data,
                    paths=paths,
                    required=action.outcome in {Outcome.FAILED, Outcome.INTERRUPTED},
                )
            )
    blocks.extend(
        block(
            Field.PATHS,
            {
                "path": p.path,
                "area": p.area.value,
                "result": p.result.value,
                "reason": p.reason,
                "attribution": p.attribution,
            },
            paths=(p.path,),
        )
        for p in packet.comparison.paths
        if p.path is not None
    )
    selected_at = cp.committed_at
    blocks.extend(
        block(
            Field.NOTES,
            {
                "note": n.note_id,
                "source": n.source.value,
                "author": n.author,
                "session": n.session_id,
                "hook": n.hook,
                "recorded_at": n.recorded_at,
                # A note written after the selected checkpoint may describe work the
                # selected state does not contain.
                "after_selected_checkpoint": n.recorded_at > selected_at,
                "truncated": n.truncated,
                "redactions": n.redactions,
                "text": n.text,
            },
        )
        for n in packet.notes
    )
    for kind, checkpoints in (
        ("late", selection.post_handoff_activity),
        ("uncertain", selection.uncertain_activity),
        ("other_non_holder", selection.other_non_holder_activity),
    ):
        blocks.extend(
            block(
                Field.ACTIVITY,
                {
                    "kind": kind,
                    "checkpoint": c.checkpoint_id,
                    "session": c.session_id,
                    "seq": c.seq,
                },
            )
            for c in checkpoints
        )
    return tuple(blocks)
