"""Wave-1 shared records and enums (01-contracts §2 and §3).

Records are frozen, slotted dataclasses; collections inside them are tuples or
read-only mappings. Unknown is a value: a field a capture source might not provide
is either an explicit ``UNKNOWN`` member or ``None`` with a documented meaning.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from parallax.contracts._compat import StrEnum

FieldValue = str | int | bool | None


# --------------------------------------------------------------------------- enums


class Coverage(StrEnum):
    """Event coverage for a session (v5 §4)."""

    CONTIGUOUS = "contiguous"  # contiguous within the declared observable stream
    KNOWN_LOSS = "known_loss"  # a gap record proves loss
    UNKNOWN = "unknown"  # default when completeness cannot be shown


class FsStability(StrEnum):
    """Filesystem observation result (v5 §4)."""

    STABLE = "stable"
    UNSTABLE = "unstable"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"


class TaskState(StrEnum):
    ACTIVE = "active"
    INTERRUPTED = "interrupted"
    COMPLETED = "completed"
    ABANDONED = "abandoned"


OPEN_TASK_STATES: frozenset[TaskState] = frozenset({TaskState.ACTIVE, TaskState.INTERRUPTED})
CLOSED_TASK_STATES: frozenset[TaskState] = frozenset({TaskState.COMPLETED, TaskState.ABANDONED})


class AttemptReason(StrEnum):
    INITIAL = "initial"
    EXPLICIT_NEW = "explicit_new"
    REPLACEMENT = "replacement"


class RequestKind(StrEnum):
    INITIAL = "initial"
    AMENDMENT = "amendment"
    REPLACEMENT = "replacement"
    AMBIGUOUS = "ambiguous"


class EventKind(StrEnum):
    """Normalised adapter events."""

    SESSION_STARTED = "session_started"
    PROMPT_SUBMITTED = "prompt_submitted"
    TOOL_COMPLETED = "tool_completed"
    FILE_EDITED = "file_edited"
    PLAN_UPDATED = "plan_updated"
    COMMAND_FINISHED = "command_finished"
    TURN_STOPPED = "turn_stopped"
    TURN_FAILED = "turn_failed"  # includes rate limit where the adapter reports it
    COMPACTING = "compacting"
    SESSION_ENDED = "session_ended"


class Outcome(StrEnum):
    """Action outcome. FAILED, INTERRUPTED and NOT_RUN stay distinct (v5 §4)."""

    OK = "ok"
    FAILED = "failed"
    INTERRUPTED = "interrupted"
    NOT_RUN = "not_run"
    UNKNOWN = "unknown"


class Area(StrEnum):
    STAGED = "staged"
    UNSTAGED = "unstaged"
    UNTRACKED = "untracked"


class EntryStatus(StrEnum):
    INCLUDED = "included"
    EXCLUDED = "excluded"
    UNREADABLE = "unreadable"
    MISSING = "missing"
    OVERSIZED = "oversized"
    UNSTABLE = "unstable"
    UNSUPPORTED = "unsupported"


class Comparison(StrEnum):
    """Source versus destination observation (v5 §4 resume step 5)."""

    SAME = "same"
    CHANGED = "changed"
    MISSING_IN_DESTINATION = "missing_in_destination"
    NEW_IN_DESTINATION = "new_in_destination"
    UNKNOWN = "unknown"


# ------------------------------------------------------------------------- records


@dataclass(frozen=True, slots=True)
class RepoRegistration:
    repo_id: str
    store_id: str
    git_common_dir: str  # observation used to map linked worktrees to one repo
    display_name: str
    team_repo_id: str | None  # set only by authorised team registration (P6)
    registered_at: str


@dataclass(frozen=True, slots=True)
class Worktree:
    worktree_id: str
    repo_id: str
    last_seen_path: str  # observation; may change (moved worktree)
    shared_mode: bool  # explicit shared-worktree mode, never inferred (v5 §4)
    registered_at: str


@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    store_id: str
    repo_id: str
    initial_goal: str  # immutable; from explicit `parallax task start`
    state: TaskState
    holder_generation: int  # local to one store (v5 §4)
    holder_session_id: str | None
    current_checkpoint_id: str | None
    parent_task_id: str | None  # set when imported from another machine (new lineage)
    created_at: str


@dataclass(frozen=True, slots=True)
class RequestUpdate:
    task_id: str
    seq: int
    kind: RequestKind
    text: str | None  # None when withheld by capture policy
    text_digest: str  # see parallax.contracts.digest.text_digest
    recorded_at: str


@dataclass(frozen=True, slots=True)
class Attempt:
    attempt_id: str
    task_id: str
    seq: int
    reason: AttemptReason
    started_at: str


@dataclass(frozen=True, slots=True)
class Session:
    session_id: str
    task_id: str
    attempt_id: str
    adapter: str  # "claude_code" | "codex" | ...
    adapter_version: str  # pinned version string, or "unknown"
    adapter_session_ref: str | None
    worktree_id: str
    observed_branch: str | None
    observed_head: str | None
    started_at: str


@dataclass(frozen=True, slots=True)
class CapturedEvent:
    session_id: str
    kind: EventKind
    source_event_id: str | None  # adapter's stable id, if any
    source_offset: int | None  # durable offset, if any
    observed_at: str
    fields: Mapping[str, FieldValue]  # allowlisted only (01-contracts §3.3)

    @property
    def has_source_identity(self) -> bool:
        return self.source_event_id is not None or self.source_offset is not None


@dataclass(frozen=True, slots=True)
class TestRun:
    __test__ = False  # not a pytest test class

    command_digest: str
    program: str  # first token only, e.g. "pytest"
    scope: str | None  # e.g. "tests/unit/test_x.py", post-exclusion
    environment_summary: str  # e.g. "py3.12 linux"; no env values
    outcome: Outcome
    exit_code: int | None
    observation_id: str | None  # snapshot the result belongs to


@dataclass(frozen=True, slots=True)
class ActionOutcome:
    kind: EventKind
    target: str | None  # path or program, post-exclusion
    outcome: Outcome
    test: TestRun | None


@dataclass(frozen=True, slots=True)
class PlanSnapshot:
    source: str  # e.g. "claude_code.todo", "explicit_cli"
    captured_at: str
    items: tuple[tuple[str, str], ...]  # (status, text), statuses as reported


@dataclass(frozen=True, slots=True)
class ObservedEntry:
    path: str | None  # root-relative, filesystem-native; None if policy hides it
    path_token: str | None  # stable opaque token when the path is hidden
    area: Area
    status: EntryStatus
    digest: str | None
    size: int | None

    def __post_init__(self) -> None:
        if self.path is None and self.path_token is None:
            raise ValueError("an observed entry needs a path or a path token")


@dataclass(frozen=True, slots=True)
class WorktreeObservation:
    observation_id: str
    worktree_id: str
    started_at: str
    ended_at: str
    head_start: str | None
    head_end: str | None
    index_fingerprint: str | None
    working_fingerprint: str | None
    entries: tuple[ObservedEntry, ...]
    stability: FsStability
    omitted_count: int


@dataclass(frozen=True, slots=True)
class Checkpoint:
    """A durable capture point. ``seq``, ``committed_at`` and possibly ``coverage``
    are assigned by :meth:`LedgerStore.commit_checkpoint`; drafts may leave
    ``checkpoint_id`` empty to have one generated."""

    checkpoint_id: str
    session_id: str
    seq: int  # per session, gapless, starting at 1
    source_first: str | None  # first source event id/offset covered
    source_last: str | None
    request_seq: int  # request revision in force
    plan: PlanSnapshot | None  # keeps its own source and age
    actions: tuple[ActionOutcome, ...]
    coverage: Coverage
    observation_id: str | None
    committed_at: str
    # Assigned under the takeover/checkpoint lock, never trusted from a draft.
    # Both None means legacy/imported history with unknown ownership attribution.
    holder_generation_at_commit: int | None = None
    holder_session_id_at_commit: str | None = None


@dataclass(frozen=True, slots=True)
class CaptureGap:
    gap_id: str
    session_id: str
    from_ref: str | None
    to_ref: str | None
    reason: str  # payload-free description
    recorded_at: str


@dataclass(frozen=True, slots=True)
class TakeoverRequest:
    task_id: str
    source_session_id: str
    selected_checkpoint_id: str
    expected_source_tip: str  # source session's latest checkpoint when selected
    expected_generation: int
    successor_session_id: str
    # Required, including explicit historical selections; None checks an empty pointer.
    expected_current_checkpoint_id: str | None


@dataclass(frozen=True, slots=True)
class Handoff:
    handoff_id: str
    task_id: str
    source_session_id: str
    selected_checkpoint_id: str
    expected_source_tip: str
    expected_generation: int
    successor_session_id: str
    resulting_generation: int
    committed_at: str
