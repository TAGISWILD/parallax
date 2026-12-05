"""Local CLI composition. Capture identity and durable writes stay in P1's APIs."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from parallax.adapters import registry
from parallax.capture import identity
from parallax.capture.policy import load_policy, load_token_key
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.records import Session, Task, WorktreeObservation
from parallax.contracts.store import InvalidRecordError
from parallax.handoff.approval_config import load_approval
from parallax.handoff.delivery import Approval, Destination, Field, deliver
from parallax.handoff.delivery_blocks import packet_blocks
from parallax.handoff.delivery_log import LocalDeliveryLog
from parallax.handoff.packet import HandoffPacket, PacketBuilder
from parallax.handoff.resume import ResumeService, Selection
from parallax.observe.worktree import observe_worktree
from parallax.store.sqlite import SqliteLedgerStore


class Context:
    def __init__(self, cwd: Path) -> None:
        self.cwd = cwd.resolve()
        self.store = SqliteLedgerStore()

    def registration(self) -> identity.Registration:
        reg = identity.resolve(self.cwd, self.store, refresh=False)
        if reg is None:
            raise InvalidRecordError("worktree is not registered; run parallax repo register")
        return reg

    def task(self, task_id: str | None = None) -> Task:
        reg = self.registration()
        wanted = task_id or identity.selected_task(reg.dirs, self.store)
        if wanted is None:
            raise InvalidRecordError("no task selected; use --task or parallax task select ID")
        task = self.store.task(wanted)
        if task.repo_id != reg.repo.repo_id:
            raise InvalidRecordError("task belongs to a different repository")
        return task

    def packet(
        self, task_id: str | None, checkpoint_id: str | None
    ) -> tuple[Selection, HandoffPacket]:
        task = self.task(task_id)
        selection = ResumeService(self.store).select(task.task_id, checkpoint_id)
        reg = self.registration()
        # Always observe again, including in the same worktree. Never substitute
        # the saved observation or claim the live P1 observer is already qualified.
        destination: WorktreeObservation = observe_worktree(
            reg.worktree,
            load_policy(self.cwd),
            10_000,
            token_key=load_token_key(self.store.root),
            root=reg.dirs.toplevel,
        )
        manifest = _source_manifest(selection.source_session)
        return selection, PacketBuilder(self.store).build(selection, destination, manifest=manifest)

    def prepare(
        self,
        packet: HandoffPacket,
        session_id: str,
        provider: str,
        fields: list[Field],
        budget: int,
    ) -> str:
        session = self.store.session(session_id)
        reg = self.registration()
        if (
            session.task_id != packet.task.task_id
            or session.worktree_id != reg.worktree.worktree_id
            or session.attempt_id != self.store.attempts(packet.task.task_id)[-1].attempt_id
        ):
            raise InvalidRecordError(
                "successor session must belong to this task, worktree and current attempt"
            )
        destination = Destination(session.adapter, provider, "cli", session.adapter_version)
        approved = load_approval(self.store.root.resolve(), destination)
        approval = Approval(destination, approved.fields | frozenset(fields))
        result = deliver(
            destination,
            packet_blocks(packet),
            budget,
            recorder=LocalDeliveryLog(self.store.root.resolve() / "delivery" / "receipts.jsonl"),
            approval=approval,
            explicit_resume=True,
            exclude_globs=load_policy(self.cwd).exclude_globs,
        )
        return result.output

    def status(self, task_id: str | None = None) -> dict[str, Any]:
        reg = identity.resolve(self.cwd, self.store, refresh=False)
        if reg is None or (
            task_id is None and identity.selected_task(reg.dirs, self.store) is None
        ):
            return {
                "schema_version": 1,
                "registered": reg is not None,
                "capture": "no_task_selected" if reg else "not_registered",
                "sessions": [],
            }
        task = self.task(task_id)
        sessions = self.store.sessions(task.task_id)
        return {
            "schema_version": 1,
            "task": asdict(task),
            "attempt": asdict(self.store.attempts(task.task_id)[-1]),
            "sessions": [
                {
                    "session": asdict(s),
                    "coverage": self.store.coverage(s.session_id)[0].value,
                    "last_event_at": self.store.coverage(s.session_id)[1],
                    "last_checkpoint_at": self.store.coverage(s.session_id)[2],
                }
                for s in sessions
            ],
        }


def _source_manifest(session: Session) -> CapabilityManifest | None:
    """The pinned manifest for the source session; ``None`` keeps it unqualified."""
    try:
        adapter = registry.get(session.adapter)
    except KeyError:
        return None
    return adapter.manifest(session.adapter_version)
