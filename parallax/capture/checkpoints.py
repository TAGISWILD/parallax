"""Checkpoint builder (P1 S11; v5 §3 checkpoint record, §4).

* Triggers: ``TURN_STOPPED``, ``TURN_FAILED``, ``COMPACTING``, ``SESSION_ENDED`` and a
  ``COMMAND_FINISHED`` that ran tests. At most one per ``CHECKPOINT_MIN_INTERVAL_S``
  per session, except failure and end events.
* Contents: source range, request revision in force, the latest plan with its source
  and age, the action outcomes since the previous checkpoint, coverage and an
  observation reference. Test results stay attached to their command and observation.
* Source refs are ``L<local event number>`` plus ``:<source id or offset>`` when the
  adapter provides one, so the next checkpoint knows where the previous one ended.
* Observation must fit the hook budget. If it does not, the checkpoint commits with
  ``observation_id=None`` and a bounded background job observes later and attaches the
  result by committing a *new* checkpoint (checkpoints are immutable).
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
from datetime import timedelta
from pathlib import Path

from parallax.contracts import clock
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import (
    ActionOutcome,
    CapturedEvent,
    Checkpoint,
    EventKind,
    FsStability,
    Outcome,
    PlanSnapshot,
    Session,
    TestRun,
)
from parallax.contracts.store import LedgerStore
from parallax.observe.worktree import observe_worktree
from parallax.store.limits import (
    BACKGROUND_SCAN_BUDGET_MS,
    CHECKPOINT_MIN_INTERVAL_S,
    OBSERVE_QUEUE_MAX,
)

TRIGGERS = frozenset(
    {EventKind.TURN_STOPPED, EventKind.TURN_FAILED, EventKind.COMPACTING, EventKind.SESSION_ENDED}
)
UNTHROTTLED = frozenset({EventKind.TURN_FAILED, EventKind.SESSION_ENDED})
ACTION_KINDS = frozenset({EventKind.FILE_EDITED, EventKind.COMMAND_FINISHED, EventKind.TURN_FAILED})
QUEUE_DIR = "observe-queue"


def is_trigger(event: CapturedEvent) -> bool:
    if event.kind in TRIGGERS:
        return True
    return event.kind is EventKind.COMMAND_FINISHED and event.fields.get("test_scope") is not None


def should_checkpoint(
    event: CapturedEvent,
    last_checkpoint_at: str | None,
    *,
    now: str | None = None,
    min_interval_s: int = CHECKPOINT_MIN_INTERVAL_S,
) -> bool:
    if not is_trigger(event):
        return False
    if event.kind in UNTHROTTLED or last_checkpoint_at is None:
        return True
    elapsed = clock.parse_time(now or clock.now()) - clock.parse_time(last_checkpoint_at)
    return elapsed >= timedelta(seconds=min_interval_s)


def _ref(number: int, event: CapturedEvent) -> str:
    if event.source_event_id is not None:
        return f"L{number}:{event.source_event_id}"
    if event.source_offset is not None:
        return f"L{number}:{event.source_offset}"
    return f"L{number}"


def covered_until(checkpoint: Checkpoint | None) -> int:
    """Local event number the checkpoint's source range ends at (0 if none)."""
    if checkpoint is None or not checkpoint.source_last:
        return 0
    head = checkpoint.source_last.split(":", 1)[0]
    return int(head[1:]) if head.startswith("L") and head[1:].isdigit() else 0


def _outcome(value: object) -> Outcome:
    try:
        return Outcome(str(value))
    except ValueError:
        return Outcome.UNKNOWN


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _action(event: CapturedEvent, observation_id: str | None) -> ActionOutcome:
    fields = event.fields
    if event.kind is EventKind.TURN_FAILED:
        return ActionOutcome(event.kind, None, Outcome.FAILED, None)
    if event.kind is EventKind.FILE_EDITED:
        target = fields.get("target_path")
        return ActionOutcome(
            event.kind,
            target if isinstance(target, str) else None,
            _outcome(fields.get("outcome")),
            None,
        )
    program = str(fields.get("program") or "")
    outcome = _outcome(fields.get("outcome"))
    scope = fields.get("test_scope")
    test = None
    if isinstance(scope, str):
        test = TestRun(
            command_digest=str(fields.get("command_digest") or ""),
            program=program,
            scope=scope,
            environment_summary=sys.platform,  # the OS is shared; interpreter versions are not
            outcome=outcome,
            exit_code=_int(fields.get("exit_code")),
            observation_id=observation_id,
        )
    return ActionOutcome(event.kind, program or None, outcome, test)


def _plan(events: list[CapturedEvent], adapter: str) -> PlanSnapshot | None:
    for event in reversed(events):
        if event.kind is EventKind.PLAN_UPDATED and isinstance(event.fields.get("plan_items"), str):
            try:
                raw = json.loads(str(event.fields["plan_items"]))
                items = tuple((str(s), str(t)) for s, t in raw)
            except (ValueError, TypeError):
                return None
            return PlanSnapshot(f"{adapter}.plan", event.observed_at, items)
    return None


def build_draft(store: LedgerStore, session: Session, observation_id: str | None) -> Checkpoint:
    events = store.events(session.session_id)
    previous = store.checkpoints(session.session_id)
    start = covered_until(previous[-1] if previous else None)
    new = events[start:]
    coverage = store.coverage(session.session_id)[0]
    return Checkpoint(
        checkpoint_id="",
        session_id=session.session_id,
        seq=0,
        source_first=_ref(start + 1, new[0]) if new else None,
        source_last=_ref(len(events), events[-1]) if events else None,
        request_seq=len(store.requests(session.task_id)),
        plan=_plan(events, session.adapter),
        actions=tuple(_action(e, observation_id) for e in new if e.kind in ACTION_KINDS),
        coverage=coverage,
        observation_id=observation_id,
        committed_at="",
    )


def observe_for_checkpoint(
    store: LedgerStore, session: Session, policy: CapturePolicy, token_key: bytes, budget_ms: int
) -> str | None:
    """Observe within ``budget_ms``; return the saved observation ID, or ``None`` when the
    budget did not allow a usable result (the caller then queues a background job)."""
    worktree = store.worktree(session.worktree_id)
    obs = observe_worktree(worktree, policy, budget_ms, token_key=token_key)
    if obs.stability in (FsStability.PARTIAL, FsStability.UNAVAILABLE):
        return None
    store.save_observation(obs)
    return obs.observation_id


# ------------------------------------------------------------ background queue


def queue_observation(store_root: Path, session_id: str) -> bool:
    """Ask for a later observation of the session. Bounded; False when full or failed."""
    queue = store_root / QUEUE_DIR
    try:
        queue.mkdir(mode=0o700, exist_ok=True)
        target = queue / f"{session_id}.job"
        if target.exists():
            return True
        if sum(1 for _ in queue.glob("*.job")) >= OBSERVE_QUEUE_MAX:
            return False
        target.write_text(clock.now(), encoding="utf-8")
        return True
    except OSError:
        return False


def queued(store_root: Path) -> list[str]:
    queue = store_root / QUEUE_DIR
    return sorted(p.stem for p in queue.glob("*.job")) if queue.is_dir() else []


def run_observation_queue(
    store: LedgerStore,
    store_root: Path,
    policy: CapturePolicy,
    token_key: bytes,
    budget_ms: int = BACKGROUND_SCAN_BUDGET_MS,
) -> list[Checkpoint]:
    """Process queued observations; each attaches via a new checkpoint."""
    attached: list[Checkpoint] = []
    for session_id in queued(store_root):
        job = store_root / QUEUE_DIR / f"{session_id}.job"
        try:
            session = store.session(session_id)
            latest = store.checkpoints(session_id)
            if latest and latest[-1].observation_id is None:
                worktree = store.worktree(session.worktree_id)
                obs = observe_worktree(worktree, policy, budget_ms, token_key=token_key)
                store.save_observation(obs)
                base = latest[-1]
                draft = Checkpoint(
                    "",
                    session_id,
                    0,
                    base.source_last,
                    base.source_last,
                    base.request_seq,
                    base.plan,
                    (),
                    base.coverage,
                    obs.observation_id,
                    "",
                )
                attached.append(store.commit_checkpoint(draft))
        finally:
            with contextlib.suppress(OSError):
                job.unlink()
    return attached


def spawn_background_observer(store_root: Path) -> bool:
    """Start a detached ``python -m parallax.capture.background`` worker. Best effort."""
    kwargs: dict[str, object] = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
        "close_fds": True,
    }
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | NEW_PROCESS_GROUP
    else:
        kwargs["start_new_session"] = True
    env = {**os.environ, "PARALLAX_HOME": str(store_root)}
    try:
        subprocess.Popen(
            [sys.executable, "-m", "parallax.capture.background"],
            env=env,
            **kwargs,  # type: ignore[call-overload]
        )
    except OSError:
        return False
    return True
