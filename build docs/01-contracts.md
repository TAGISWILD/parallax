# Parallax shared contracts (P0)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../docs/getting-started.md) and [release status](../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

These are the shapes every phase codes against. They are written once, by all three owners together, as the **P0 pull request** on day 1 to 2. After M0, changing anything here needs a `contracts/*` PR approved by all three owners (see [02-git-workflow.md](02-git-workflow.md#5-changing-contracts)).

Behaviour comes from v5 §3 (identity and minimum data contracts). Where this file is more specific than v5, it is a proposal the P0 review can change.

---

## Checkpoint ownership in contract v2

- `TakeoverRequest.expected_current_checkpoint_id` is required (including an explicit `None`). Check it under the same lock/transaction as source tip and generation. A different holder can advance without changing the selected source tip or generation; explicit historical selection does not waive this check.
- Failure reason `current_checkpoint_changed` changes nothing and requires a fresh selection. Check generation first, source tip second, current pointer third to preserve existing diagnostics for same-source appends.
- Every new checkpoint records `holder_generation_at_commit` and `holder_session_id_at_commit` from the task inside the checkpoint transaction. Ignore caller-supplied draft values. A non-holder checkpoint is post-handoff activity only when its session held an earlier generation (a handoff successor at a lower generation, or the generation-0 holder named by any generation-0 checkpoint); capture by a session that never held, such as a successor before its takeover, is not late. Normal holder work stays normal across reacquisition and clock steps. This describes commit-time role, not filesystem edit authorship.
- Migration 2 applies `schema/002_checkpoint_ownership.sql` after `schema/local_v1.sql`. Legacy rows retain NULL attribution. Existing checkpoint immutability remains in force.
- `SqliteLedgerStore` applies migration 2 under `BEGIN EXCLUSIVE` and updates `schema_meta.contract_version` after the migration succeeds. `take_over` checks the pointer in its write transaction, `commit_checkpoint` records ownership from the task row in its transaction, and read-only clients read checkpoints in unmigrated v1 stores with NULL ownership.

## 1. Rules that apply to every record

1. **IDs are UUIDv7 strings** (time-ordered, generated locally). Paths, branch names, remote URLs and HEAD are *observations*, never IDs (v5 §3).
2. **Times are UTC ISO 8601 strings** with milliseconds, from one helper: `parallax.contracts.clock.now()`. Tests inject a fake clock.
3. **Records are frozen dataclasses** (`@dataclass(frozen=True, slots=True)`). Collections inside them are tuples. No ORM.
4. **Unknown is a value.** Every field that a capture source might not provide has an explicit `UNKNOWN` enum member or is `None` with a documented meaning. Never default a missing observation to a "good" value (v5 §2 adapter qualification, §4 capture).
5. **Immutable after commit.** Checkpoints, observations, handoffs, card revisions and evidence records are never updated in place. Corrections are new records.
6. **No raw prompts or transcripts by default.** Captured fields pass the capture allowlist (§5) before they reach any record (v5 §5).
7. **Contract version.** `parallax.contracts.CONTRACT_VERSION = 5`. Any change to a record, protocol or schema bumps it and adds a migration.

---

## 2. Enums (`parallax/contracts/records.py`)

```python
class Coverage(StrEnum):            # event coverage, v5 §4
    CONTIGUOUS = "contiguous"       # contiguous within the declared observable stream
    KNOWN_LOSS = "known_loss"       # a gap record proves loss
    UNKNOWN = "unknown"             # default when completeness cannot be shown

class FsStability(StrEnum):         # filesystem observation, v5 §4
    STABLE = "stable"
    UNSTABLE = "unstable"
    PARTIAL = "partial"
    UNAVAILABLE = "unavailable"

class TaskState(StrEnum):
    ACTIVE = "active"; INTERRUPTED = "interrupted"; COMPLETED = "completed"; ABANDONED = "abandoned"

class AttemptReason(StrEnum):
    INITIAL = "initial"; EXPLICIT_NEW = "explicit_new"; REPLACEMENT = "replacement"

class RequestKind(StrEnum):
    INITIAL = "initial"; AMENDMENT = "amendment"; REPLACEMENT = "replacement"; AMBIGUOUS = "ambiguous"

class EventKind(StrEnum):           # normalised adapter events
    SESSION_STARTED = "session_started"
    PROMPT_SUBMITTED = "prompt_submitted"
    TOOL_COMPLETED = "tool_completed"
    FILE_EDITED = "file_edited"
    PLAN_UPDATED = "plan_updated"
    COMMAND_FINISHED = "command_finished"
    TURN_STOPPED = "turn_stopped"
    TURN_FAILED = "turn_failed"     # includes rate limit where the adapter reports it
    COMPACTING = "compacting"
    SESSION_ENDED = "session_ended"

class Outcome(StrEnum):
    OK = "ok"; FAILED = "failed"; INTERRUPTED = "interrupted"; NOT_RUN = "not_run"; UNKNOWN = "unknown"

class Area(StrEnum):
    STAGED = "staged"; UNSTAGED = "unstaged"; UNTRACKED = "untracked"

class EntryStatus(StrEnum):
    INCLUDED = "included"; EXCLUDED = "excluded"; UNREADABLE = "unreadable"
    MISSING = "missing"; OVERSIZED = "oversized"; UNSTABLE = "unstable"; UNSUPPORTED = "unsupported"

class Comparison(StrEnum):          # source vs destination, v5 §4 step 5
    SAME = "same"; CHANGED = "changed"; MISSING_IN_DESTINATION = "missing_in_destination"
    NEW_IN_DESTINATION = "new_in_destination"; UNKNOWN = "unknown"
```

Wave-2 enums live in `cards.py`, `jobs.py` and `sync.py` (§4).

---

## 3. Wave-1 records

```python
@dataclass(frozen=True, slots=True)
class RepoRegistration:
    repo_id: str
    store_id: str
    git_common_dir: str          # observation used to map linked worktrees to one repo
    display_name: str
    team_repo_id: str | None     # set only by authorised team registration (P6)
    registered_at: str

@dataclass(frozen=True, slots=True)
class Worktree:
    worktree_id: str
    repo_id: str
    last_seen_path: str          # observation; may change (moved worktree)
    shared_mode: bool            # explicit shared-worktree mode, v5 §4
    registered_at: str

@dataclass(frozen=True, slots=True)
class Task:
    task_id: str
    store_id: str
    repo_id: str
    initial_goal: str            # immutable; from explicit `parallax task start`
    state: TaskState
    holder_generation: int       # local only, v5 §4
    holder_session_id: str | None
    current_checkpoint_id: str | None
    parent_task_id: str | None   # set when imported from another machine (new lineage)
    created_at: str

@dataclass(frozen=True, slots=True)
class RequestUpdate:
    task_id: str
    seq: int
    kind: RequestKind
    text: str | None             # None when withheld by capture policy
    text_digest: str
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
    adapter: str                 # "claude_code" | "codex" | ...
    adapter_version: str         # pinned version string, or "unknown"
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
    source_offset: int | None    # durable offset, if any
    observed_at: str
    fields: Mapping[str, str | int | bool | None]   # allowlisted only (§5)

@dataclass(frozen=True, slots=True)
class TestRun:
    command_digest: str
    program: str                 # first token only, e.g. "pytest"
    scope: str | None            # e.g. "tests/unit/test_x.py", post-exclusion
    environment_summary: str     # e.g. "py3.12 linux"; no env values
    outcome: Outcome             # FAILED, INTERRUPTED and NOT_RUN stay distinct
    exit_code: int | None
    observation_id: str | None   # snapshot the result belongs to

@dataclass(frozen=True, slots=True)
class ActionOutcome:
    kind: EventKind
    target: str | None           # path or program, post-exclusion
    outcome: Outcome
    test: TestRun | None

@dataclass(frozen=True, slots=True)
class PlanSnapshot:
    source: str                  # e.g. "claude_code.todo", "explicit_cli"
    captured_at: str
    items: tuple[tuple[str, str], ...]   # (status, text), statuses as reported

@dataclass(frozen=True, slots=True)
class ObservedEntry:
    path: str | None             # root-relative, filesystem-native normalisation; None if policy hides it
    path_token: str | None       # stable opaque token when the path is hidden
    area: Area
    status: EntryStatus
    digest: str | None
    size: int | None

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
    checkpoint_id: str
    session_id: str
    seq: int                     # per session, gapless
    source_first: str | None     # first source event id/offset covered
    source_last: str | None
    request_seq: int             # request revision in force
    plan: PlanSnapshot | None    # keeps its own source and age
    actions: tuple[ActionOutcome, ...]
    coverage: Coverage
    observation_id: str | None
    committed_at: str
    holder_generation_at_commit: int | None = None  # store-assigned; None for legacy history
    holder_session_id_at_commit: str | None = None # store-assigned; None for legacy history

@dataclass(frozen=True, slots=True)
class CaptureGap:
    gap_id: str
    session_id: str
    from_ref: str | None
    to_ref: str | None
    reason: str
    recorded_at: str

@dataclass(frozen=True, slots=True)
class TakeoverRequest:
    task_id: str
    source_session_id: str
    selected_checkpoint_id: str
    expected_source_tip: str     # checkpoint_id of the source session's latest checkpoint when selected
    expected_generation: int
    successor_session_id: str
    expected_current_checkpoint_id: str | None  # required; None checks an empty pointer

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
```

### 3.1 `LedgerStore` protocol (`parallax/contracts/store.py`)

P0 ships the protocol **and** `InMemoryLedgerStore`, a reference implementation used as a fake by P2 and as the semantic reference for P1's SQLite store. Both must pass `tests/parallax/contract/test_store_contract.py` (also written in P0).

```python
class TakeoverResult(NamedTuple):
    ok: bool
    handoff: Handoff | None
    reason: Literal["ok", "tip_advanced", "generation_changed", "current_checkpoint_changed", "not_member", "task_closed"]
    current_tip: str | None
    current_generation: int

class LedgerStore(Protocol):
    # identity
    def register_repo(self, git_common_dir: str, display_name: str) -> RepoRegistration: ...
    def register_worktree(self, repo_id: str, path: str, shared_mode: bool) -> Worktree: ...
    def start_task(self, repo_id: str, goal: str) -> tuple[Task, Attempt]: ...
    def append_request(self, task_id: str, kind: RequestKind, text: str | None) -> RequestUpdate: ...
    def new_attempt(self, task_id: str, reason: AttemptReason) -> Attempt: ...
    def open_session(self, task_id: str, adapter: str, adapter_version: str,
                     adapter_session_ref: str | None, worktree_id: str,
                     observed_branch: str | None, observed_head: str | None) -> Session: ...

    # capture (must be fast: called from hooks inside a time bound)
    def ingest(self, event: CapturedEvent) -> Literal["stored", "duplicate"]: ...
    def record_gap(self, gap: CaptureGap) -> None: ...
    def save_observation(self, obs: WorktreeObservation) -> None: ...
    def commit_checkpoint(self, draft: Checkpoint) -> Checkpoint: ...   # assigns seq; serialised with take_over

    # reads
    def task(self, task_id: str) -> Task: ...
    def tasks(self, repo_id: str, states: Iterable[TaskState] = ...) -> list[Task]: ...
    def sessions(self, task_id: str) -> list[Session]: ...
    def checkpoints(self, session_id: str, after_seq: int = 0) -> list[Checkpoint]: ...
    def observation(self, observation_id: str) -> WorktreeObservation: ...
    def coverage(self, session_id: str) -> tuple[Coverage, str | None, str | None]:
        """(coverage, last_event_at, last_checkpoint_at)"""
    def handoffs(self, task_id: str) -> list[Handoff]: ...

    # handoff (atomic with respect to commit_checkpoint)
    def take_over(self, req: TakeoverRequest) -> TakeoverResult: ...
```

Semantics the contract tests pin down (from v5 §4 resume transaction and §11 `A ·` fixtures):

- `take_over` succeeds only if the selected checkpoint belongs to the source session, the source session's latest checkpoint still equals `expected_source_tip`, and `holder_generation` still equals `expected_generation`. Otherwise it changes nothing and returns the current tip and generation.
- Two racing `take_over` calls with the same expectations: exactly one succeeds.
- After a takeover, `commit_checkpoint` from the old session still succeeds (history survives) but never changes `task.current_checkpoint_id` or the holder.
- `ingest` deduplicates by `(session_id, source_event_id)` or `(session_id, source_offset)`; with neither, it stores duplicates and the session's coverage cannot be `CONTIGUOUS`.

#### Added in the P0 implementation (review these)

Building `InMemoryLedgerStore` and the contract suite forced decisions the sketch above left open. They are implemented and tested; change them in P0 review if you disagree.

- **Extra reads and one write on the protocol:** `repo`, `worktree`, `session`, `find_session(adapter, ref)`, `requests(task_id)`, `attempts(task_id)`, `events(session_id)`, `gaps(session_id)`, and `set_task_state(task_id, state)`. P1 needs `find_session` to reuse sessions from hooks; P2 needs the request history, attempts and gaps to render a handoff.
- **Errors:** `NotFoundError`, `ConflictError`, `InvalidRecordError`, `TaskClosedError`, `IncompatibleStoreError` (for P1's old-writer refusal), all under `StoreError`.
- **`register_repo`** is idempotent per `git_common_dir` (the schema's `UNIQUE`). `register_worktree` always creates a new worktree; P1 S04 owns identity files.
- **`start_task`** also records request 1 (`INITIAL`, the goal). `append_request` refuses `INITIAL` and never creates an attempt (D4); callers call `new_attempt` explicitly. Withheld text (`None`) gets `text_digest = "withheld"`, not a hash of nothing.
- **Holder:** the first session opened on a task with no holder becomes the holder at generation 0. Later sessions hold only through `take_over`.
- **`open_session`** reuses the session with the same `(adapter, adapter_session_ref)` on the same task and raises `ConflictError` if that ref belongs to another task. It binds to the task's latest attempt and requires a worktree of the task's repo.
- **Task states:** `ACTIVE` and `INTERRUPTED` switch freely; `COMPLETED` and `ABANDONED` are final and refuse requests, attempts, sessions and takeovers (`task_closed`). A successful takeover sets an `INTERRUPTED` task back to `ACTIVE`. `tasks()` defaults to open tasks.
- **Coverage:** no events → `UNKNOWN`; any event without id or offset → `UNKNOWN` (sticky); any gap → `KNOWN_LOSS` (takes precedence); otherwise `CONTIGUOUS`. Detecting offset discontinuities and writing gaps is P1 S09's job, not the store's.
- **`commit_checkpoint`** assigns `seq` (from 1), `committed_at`, and an ID when the draft's is empty; lowers `coverage` to the session's (`weakest_coverage`); requires `1 ≤ request_seq ≤ latest request`; requires the observation to exist and to be of the session's worktree.
- **`take_over`** checks, in order: task closed → membership (source, successor and selected checkpoint all belong; successor ≠ source) → generation → tip. Any session of the task can be the source, not only the holder.
- **Schema note:** the `task` table has no `store_id` column; the SQLite store fills `Task.store_id` from `schema_meta`.

### 3.2 `Adapter` protocol (`parallax/contracts/adapters.py`)

```python
@dataclass(frozen=True, slots=True)
class CapabilityManifest:          # one per pinned adapter version, written by P3
    adapter: str
    version: str
    events: Mapping[EventKind, Literal["yes", "no", "unknown"]]
    session_identity: Literal["stable", "unstable", "unknown"]
    event_ids: Literal["ids", "offsets", "none", "unknown"]
    ordering: Literal["ordered", "unordered", "unknown"]
    known_omissions: tuple[str, ...]          # e.g. "edits made outside tool calls"
    delivery: Mapping[str, Literal["yes", "no", "unknown"]]   # "session_start", "prompt", "post_tool"
    payload_limit: str | None                 # as documented, e.g. "10000 chars"
    shutdown: str                             # what happens on kill / rate limit
    fixtures: tuple[str, ...]                 # paths under tests/parallax/fixtures/adapters/

class Adapter(Protocol):
    name: str
    def manifest(self, version: str) -> CapabilityManifest | None: ...   # None = unqualified
    def detect_version(self, payload: Mapping[str, Any]) -> str: ...
    def normalise(self, hook_name: str, payload: Mapping[str, Any]) -> list[CapturedEvent]: ...
    def render_delivery(self, hook_name: str, text: str) -> str | None: ...  # None = unsupported → CLI fallback
```

### 3.3 Capture policy (`parallax/contracts/policy.py`)

```python
@dataclass(frozen=True, slots=True)
class CapturePolicy:
    allowed_fields: frozenset[str]           # default below
    exclude_globs: tuple[str, ...]           # applied before persistence and again before egress
    hide_excluded_paths: bool                # True: excluded entries become path_token only
    store_request_text: bool                 # default False
    max_entry_bytes: int                     # observation size cap
    scan_budget_ms: int

DEFAULT_ALLOWED_FIELDS = frozenset({
    "tool", "target_path", "program", "command_digest", "exit_code",
    "outcome", "plan_items", "test_scope", "adapter_session_ref", "rate_limited",
})
DEFAULT_EXCLUDE_GLOBS = (".env", ".env.*", "**/*.pem", "**/*.key", "**/id_*", "**/secrets/**")
```

The final allowlist is P0 decision 3 ([decisions.md](decisions.md)).

---

## 4. Wave-2 records (shapes only; tables come with each phase)

These shapes are frozen in P0 so wave-2 phases can start against them. Owners may extend them through a contracts PR.

### 4.1 Cards (`parallax/contracts/cards.py`, extended by P4)

```python
class EditorialState(StrEnum): DRAFT = "draft"; CONCLUDED = "concluded"; WITHDRAWN = "withdrawn"
class Applicability(StrEnum): CHECKED = "checked"; CHANGED = "changed"; UNKNOWN = "unknown"
class AssumptionRole(StrEnum): REQUIRED = "required"; INFORMATIONAL = "informational"
class CardSource(StrEnum): EXPLICIT = "explicit"; DISTILLED = "distilled"; HUMAN = "human"

@dataclass(frozen=True, slots=True)
class Anchor:
    repo_id: str
    path: str                    # root-relative
    symbol: str | None           # qualified symbol, if any
    parser_version: str
    digest: str
    role: AssumptionRole         # unclassified → REQUIRED
    verification: str            # e.g. "symbol_digest", "file_digest", "config_key"
    observation_id: str
    expires_at: str | None

@dataclass(frozen=True, slots=True)
class Assumption:
    text: str
    role: AssumptionRole
    anchors: tuple[Anchor, ...]
    verification: str | None     # None → cannot be checked → applicability UNKNOWN
    expires_at: str | None

@dataclass(frozen=True, slots=True)
class Evidence:
    evidence_id: str
    claim: str                   # the specific claim this supports
    source_revision: str         # commit or dirty-state digest
    procedure: str               # e.g. "two-replica session test", "review"
    result: Outcome
    issuer: str
    environment: str
    assumptions: tuple[Assumption, ...]
    expires_at: str | None

@dataclass(frozen=True, slots=True)
class CardRevision:
    card_id: str
    revision_id: str
    revision_no: int
    author: str
    source: CardSource
    question: str
    conclusion: str | None       # scoped conclusion
    state: EditorialState
    evidence: tuple[Evidence, ...]
    assumptions: tuple[Assumption, ...]
    source_observation_id: str | None
    supersedes: str | None       # revision_id
    task_id: str | None
    created_at: str

class CardStore(Protocol):
    def create(self, question: str, author: str, source: CardSource, task_id: str | None) -> CardRevision: ...
    def revise(self, card_id: str, expected_revision_no: int, **changes: Any) -> CardRevision: ...
    def revision(self, revision_id: str) -> CardRevision: ...
    def latest(self, card_id: str) -> CardRevision: ...
    def candidates(self, repo_id: str, anchor_paths: Sequence[str], terms: Sequence[str], limit: int) -> list[str]: ...
```

#### Contract v3 (P4 · S01, approved by Aashutosh 2026-12-05; pending Atharva and Dhruv)

- `CardStore.create(repo_id, question, author, source, task_id)`: `repo_id` added, because cards and retrieval are per repository and a card need not belong to a task.
- `CardStore.revisions(card_id)` added. `revise` raises `RevisionConflictError(current, proposal)` on a stale `expected_revision_no`; nothing is written and the proposal is kept on the error.
- Schema `003_cards.sql`: immutable `card_revision`, `evidence`, `assumption`, `anchor`; append-only `card_approval`, `applicability_check`, `card_quarantine`; local conflict sets and resolutions; `attempt_budget` holds only per-attempt limits, and spending is summed from the immutable `card_delivery` log; FTS5 `card_text` for lexical lookup. Approval, applicability and quarantine attach to an exact revision, so they never carry over to a new one.

#### Contract v6: working notes (D19; approved by Aashutosh 2026-12-06, pending Atharva and Dhruv)

- `parallax/contracts/notes.py`: `WorkingNote` (note, task, optional session, `NoteSource` = `agent_last_message` | `explicit`, hook, author, redacted text of at most 4,000 characters, original length, truncated, redaction count, time) and `MAX_NOTE_CHARS`.
- `006_working_notes.sql`: immutable `working_note` table; an agent note must name its session and hook.
- No `LedgerStore` protocol change: notes are read and written through `parallax.capture.notes.NotesStore` on the SQLite ledger (in-memory stores have no notes).
- New sub-flag `parallax_notes` (default off; `PARALLAX_NOTES`), new delivery field `notes` (P2's `Field.NOTES`), and `HandoffPacket.notes` (newest first, at most 3).

#### Contract v15: working-note anchor (proposed; needs the three-owner review)

- `015_note_anchor.sql`: `working_note` gains `checkpoint_id`, `holder_generation_at_commit` and `holder_session_id_at_commit`, all nullable. `NotesStore.add` fills them inside the note's own write transaction from the note's session's latest checkpoint and the task row, as checkpoints record ownership (v2). A caller cannot set them. Rows written earlier stay NULL: their order against checkpoints cannot be reconstructed from timestamps.
- `WorkingNote` gains the same three optional fields.
- Consumer: handoff evidence retrieval (`parallax/understanding/evidence.py`) includes a note only when its anchor is inside the handoff boundary and the note's session was the holder then.
- The migration is additive and the store check refuses a version that disagrees with the columns. Clients older than v15 stop writing, as for every bump.

### 4.2 Hosted jobs (`parallax/contracts/jobs.py`, extended by P5)

```python
@dataclass(frozen=True, slots=True)
class ConsentGeneration:
    provider: str
    generation: int
    granted_at: str
    withdrawn_at: str | None
    payload_classes: frozenset[str]

@dataclass(frozen=True, slots=True)
class HostedJob:
    job_id: str
    provider: str
    consent_generation: int
    source_session_id: str
    source_range: tuple[str | None, str | None]
    payload: bytes               # ≤ 8 KiB UTF-8, minimised
    byte_count: int
    created_at: str
    expires_at: str              # created_at + 24 h
    source_deletion_generation: int
```

### 4.2.1 Proposed v4 jobs persistence (P5; three-owner review pending)

D16(b) selects local models only. The historical `HostedJob`/`hosted_job` names do
not authorize a hosted transport. `004_jobs.sql` follows merged `003_cards.sql`;
clients older than contract v4 must stop writing after migration.

The proposal adds exact consent generations, one active generation per provider,
checkpoint/session ownership validation, binary payload bounds, atomic per-source
admission/loss cursors, source suppression generations, attempt receipts and
quarantined draft bodies. Queue bound: 1 MiB; request/response: 8 KiB; expiry: 24h
from the oldest traceable covered source capture (empty checkpoints use commit
time; untraceable outcomes are refused). Failed minimisation writes no payload and advances
the cursor with a loss marker only if that transaction commits. No skipped source
checkpoint sequence is silently acknowledged. Source session, checkpoint, deletion
generation, provider and consent generation are immutable after job insertion, including updates that would otherwise
form another valid session/checkpoint pair. Loss-marker reasons are constrained on
insert and update to `no_consent`, `source_suppressed`, `capture_time_unavailable`,
`expired_at_admission`, `queue_full` or `minimisation_failed`; arbitrary diagnostics
and the successful admission result `queued` are not marker reasons.

All consent/source mutators coordinate with request initiation through the same
inter-process dispatch lock. A separate worker lease prevents concurrent recovery
of live requests. Persisted dispatch permission is revalidated after connecting,
immediately before request bytes, and before storing output. No SQL transaction
spans model I/O. Crashed/ambiguous sends may retry once, with duplicate possibility
accounted for. Output remains quarantined and generation/TTL-fenced.

Source suppression here covers P5 derivatives only; it does not implement P1/P6
source-content deletion. CardStore needs a separately reviewed atomic draft/job
link and deletion-read policy before P5 proposals can become reusable revisions.
See `proposals/p5-jobs-v4.md` for the proposed split and required integration API.

### 4.3 Sync (`parallax/contracts/sync.py`, extended by P6)

```python
@dataclass(frozen=True, slots=True)
class SyncOperation:
    operation_id: str
    actor: str                   # filled from authenticated identity server-side
    scope: str
    object_type: str
    object_id: str
    action: str
    expected_version: int | None
    request_digest: str          # canonical digest of the request body
    protocol_version: int
    depends_on: tuple[str, ...]

@dataclass(frozen=True, slots=True)
class Receipt:
    operation_id: str
    request_digest: str
    result: Literal["applied", "conflict", "rejected", "expired"]
    object_version: int | None   # no private response body

@dataclass(frozen=True, slots=True)
class SyncState:
    cursor: str                  # opaque
    snapshot_watermark: str | None
    access_generation: str       # opaque
    rebuild: Literal["none", "required", "running"]
```

---

## 5. Local schema v1 (`parallax/contracts/schema/local_v1.sql`)

Wave-1 tables only. Later migrations are numbered in merge order: `002_checkpoint_ownership.sql` (v2, PR #3), `003_cards.sql` (v3, P4); P5 and P6 take the next free numbers for jobs and sync. Connection settings (`journal_mode=WAL`, `foreign_keys=ON`, `busy_timeout`) are set by the store at connect time, not in the schema.

```sql
CREATE TABLE schema_meta (
  key   TEXT PRIMARY KEY,
  value TEXT NOT NULL
);  -- contract_version, store_id, created_at

CREATE TABLE repo_registration (
  repo_id        TEXT PRIMARY KEY,
  store_id       TEXT NOT NULL,
  git_common_dir TEXT NOT NULL UNIQUE,
  display_name   TEXT NOT NULL,
  team_repo_id   TEXT,
  registered_at  TEXT NOT NULL
);

CREATE TABLE worktree (
  worktree_id    TEXT PRIMARY KEY,
  repo_id        TEXT NOT NULL REFERENCES repo_registration(repo_id),
  last_seen_path TEXT NOT NULL,
  shared_mode    INTEGER NOT NULL DEFAULT 0 CHECK (shared_mode IN (0, 1)),
  registered_at  TEXT NOT NULL
);

CREATE TABLE task (
  task_id               TEXT PRIMARY KEY,
  repo_id               TEXT NOT NULL REFERENCES repo_registration(repo_id),
  initial_goal          TEXT NOT NULL,
  state                 TEXT NOT NULL CHECK (state IN ('active','interrupted','completed','abandoned')),
  holder_generation     INTEGER NOT NULL DEFAULT 0,
  holder_session_id     TEXT,
  current_checkpoint_id TEXT,
  parent_task_id        TEXT REFERENCES task(task_id),
  created_at            TEXT NOT NULL
);

CREATE TABLE request_update (
  task_id     TEXT NOT NULL REFERENCES task(task_id),
  seq         INTEGER NOT NULL,
  kind        TEXT NOT NULL CHECK (kind IN ('initial','amendment','replacement','ambiguous')),
  text        TEXT,
  text_digest TEXT NOT NULL,
  recorded_at TEXT NOT NULL,
  PRIMARY KEY (task_id, seq)
);

CREATE TABLE attempt (
  attempt_id TEXT PRIMARY KEY,
  task_id    TEXT NOT NULL REFERENCES task(task_id),
  seq        INTEGER NOT NULL,
  reason     TEXT NOT NULL CHECK (reason IN ('initial','explicit_new','replacement')),
  started_at TEXT NOT NULL,
  UNIQUE (task_id, seq)
);

CREATE TABLE session (
  session_id          TEXT PRIMARY KEY,
  task_id             TEXT NOT NULL REFERENCES task(task_id),
  attempt_id          TEXT NOT NULL REFERENCES attempt(attempt_id),
  adapter             TEXT NOT NULL,
  adapter_version     TEXT NOT NULL,
  adapter_session_ref TEXT,
  worktree_id         TEXT NOT NULL REFERENCES worktree(worktree_id),
  observed_branch     TEXT,
  observed_head       TEXT,
  started_at          TEXT NOT NULL,
  ended_at            TEXT
);
CREATE UNIQUE INDEX session_adapter_ref ON session(adapter, adapter_session_ref)
  WHERE adapter_session_ref IS NOT NULL;

CREATE TABLE captured_event (
  session_id      TEXT NOT NULL REFERENCES session(session_id),
  local_seq       INTEGER NOT NULL,
  kind            TEXT NOT NULL,
  source_event_id TEXT,
  source_offset   INTEGER,
  observed_at     TEXT NOT NULL,
  fields_json     TEXT NOT NULL,
  PRIMARY KEY (session_id, local_seq)
);
CREATE UNIQUE INDEX captured_event_src_id  ON captured_event(session_id, source_event_id) WHERE source_event_id IS NOT NULL;
CREATE UNIQUE INDEX captured_event_src_off ON captured_event(session_id, source_offset)   WHERE source_offset IS NOT NULL;

CREATE TABLE session_capture_state (
  session_id         TEXT PRIMARY KEY REFERENCES session(session_id),
  coverage           TEXT NOT NULL CHECK (coverage IN ('contiguous','known_loss','unknown')),
  last_source_ref    TEXT,
  last_event_at      TEXT,
  last_checkpoint_at TEXT
);

CREATE TABLE capture_gap (
  gap_id      TEXT PRIMARY KEY,
  session_id  TEXT NOT NULL REFERENCES session(session_id),
  from_ref    TEXT,
  to_ref      TEXT,
  reason      TEXT NOT NULL,
  recorded_at TEXT NOT NULL
);

CREATE TABLE worktree_observation (
  observation_id      TEXT PRIMARY KEY,
  worktree_id         TEXT NOT NULL REFERENCES worktree(worktree_id),
  started_at          TEXT NOT NULL,
  ended_at            TEXT NOT NULL,
  head_start          TEXT,
  head_end            TEXT,
  index_fingerprint   TEXT,
  working_fingerprint TEXT,
  stability           TEXT NOT NULL CHECK (stability IN ('stable','unstable','partial','unavailable')),
  omitted_count       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE observed_entry (
  observation_id TEXT NOT NULL REFERENCES worktree_observation(observation_id),
  entry_no       INTEGER NOT NULL,
  path           TEXT,
  path_token     TEXT,
  area           TEXT NOT NULL CHECK (area IN ('staged','unstaged','untracked')),
  status         TEXT NOT NULL CHECK (status IN ('included','excluded','unreadable','missing','oversized','unstable','unsupported')),
  digest         TEXT,
  size           INTEGER,
  PRIMARY KEY (observation_id, entry_no),
  CHECK (path IS NOT NULL OR path_token IS NOT NULL)
);

CREATE TABLE checkpoint (
  checkpoint_id    TEXT PRIMARY KEY,
  session_id       TEXT NOT NULL REFERENCES session(session_id),
  seq              INTEGER NOT NULL,
  source_first     TEXT,
  source_last      TEXT,
  request_seq      INTEGER NOT NULL,
  plan_json        TEXT,
  actions_json     TEXT NOT NULL,
  coverage         TEXT NOT NULL CHECK (coverage IN ('contiguous','known_loss','unknown')),
  observation_id   TEXT REFERENCES worktree_observation(observation_id),
  committed_at     TEXT NOT NULL,
  UNIQUE (session_id, seq)
);
CREATE TRIGGER checkpoint_immutable BEFORE UPDATE ON checkpoint
BEGIN SELECT RAISE(ABORT, 'checkpoint is immutable'); END;
CREATE TRIGGER observation_immutable BEFORE UPDATE ON worktree_observation
BEGIN SELECT RAISE(ABORT, 'observation is immutable'); END;

CREATE TABLE handoff (
  handoff_id             TEXT PRIMARY KEY,
  task_id                TEXT NOT NULL REFERENCES task(task_id),
  source_session_id      TEXT NOT NULL REFERENCES session(session_id),
  selected_checkpoint_id TEXT NOT NULL REFERENCES checkpoint(checkpoint_id),
  expected_source_tip    TEXT NOT NULL,
  expected_generation    INTEGER NOT NULL,
  successor_session_id   TEXT NOT NULL REFERENCES session(session_id),
  resulting_generation   INTEGER NOT NULL,
  committed_at           TEXT NOT NULL,
  UNIQUE (task_id, resulting_generation)
);
```

`UNIQUE (task_id, resulting_generation)` is the backstop that makes a racing second takeover fail even if application logic is wrong.

---

## 6. Module interfaces between phases

| Provider → consumer | Interface | Defined in |
|---|---|---|
| P1 → P2 | `LedgerStore` (SQLite), `observe.observe_worktree(worktree, policy) -> WorktreeObservation` | §3.1, P1 doc |
| P1 → P4 | `LedgerStore` reads; `observe.observe_worktree` for applicability | §3.1 |
| P2 → P4 | `handoff.delivery.deliver(destination, blocks, budget) -> DeliveryResult` (P4 adds card blocks to the same delivery path) | P2 doc |
| P3 → P1 | `CapabilityManifest` files and recorded fixtures per pinned adapter | §3.2, P3 doc |
| P3 → all | `tests/benchmarks/parallax/` harness and `scorecard.toml` | P3 doc |
| P4 → P5 | `CardStore.create/revise` with `source=DISTILLED` | §4.1 |
| P4 → P6 | `CardRevision` + publication preview (`cards.publish.preview(revision, audience)`) | P4 doc |
| P5 → P4 | Draft revisions only; never concludes or approves | P5 doc |
| P6 → P4 | `sync.projections.current(viewer)` for team candidates (Stage D only) | P6 doc |

---

## 7. P0 pull request checklist

One PR, branch `contracts/p0-initial`, opened by Aashutosh, reviewed by all three.

- [x] `pyproject.toml`: add `parallax*` to `[tool.setuptools.packages.find] include`, `parallax` to `[tool.mypy] packages`, and the script `parallax = "parallax.cli:main"` (standalone `parallaxio` package in this repo; formerly `parallax-ctx`, D7)
- [x] CI lint commands cover `parallax` (`ruff check prism parallax tests`, `ruff format --check prism parallax tests`)
- [x] `parallax/__init__.py`, `parallax/flags.py` (flag reading, 02-git-workflow §7), `parallax/cli.py` stub that prints "Parallax is disabled" unless enabled
- [x] `parallax/contracts/`: `clock.py`, `ids.py` (UUIDv7), `records.py`, `policy.py`, `store.py` (protocol + `InMemoryLedgerStore`), `adapters.py`, `cards.py`, `jobs.py`, `sync.py`, `schema/local_v1.sql`, `CONTRACT_VERSION = 1`
- [x] `tests/parallax/contract/test_store_contract.py`: parametrised over store factories; the in-memory store passes; P1 adds the SQLite factory
- [x] `tests/parallax/conftest.py`: fake clock, temp app-data dir, `PARALLAX_HOME` override
- [ ] `decisions.md` D1 to D8 filled in
- [ ] Tag `parallax-m0` after merge

**P0 status (5 Dec 2026):** code items above are done on branch `contracts/p0-initial` in the standalone `parallax` repo: 85 tests pass (46 in the shared store contract suite), `ruff` and `mypy --strict` are clean, and the wheel ships `local_v1.sql`. Still open: D1 to D6 and D8 need all three owners, then review, merge and the `parallax-m0` tag.


## Contract v5 proposal: distilled CardStore origin and purge

Requires a separate `contracts/*` PR and approval from all three owners. Migration
`005_distilled_cards.sql` adds no automatic materialization or reuse.

`CardStore.materialize_distilled(job_id, author, expected_body,
expected_projection_sha256)` atomically compares the caller's checked staged
snapshot, checks the original job's consent/source generation and expiry, and
creates a quarantined `DISTILLED` `DRAFT`. Repository and task come from the source
session, never caller-supplied addressing. No verified evidence is inferred from
a checkpoint ID. Repeats return the original revision; suppression cannot be
bypassed by creating a replacement card for the same job.

`distill_draft_projection` records the canonical admitted projection's SHA-256
with accepted output. Existing v4 drafts have no digest and cannot materialize.
`distill_card_origin` binds one job to one card and initial revision. The binding
is immutable and retained as opaque IDs after logical purge. Later revisions
retain this origin even if a human edits or concludes them.

Discard atomically deletes all linked card revisions, evidence/assumptions/anchors,
approvals/applicability/quarantine and FTS rows. Job and attempt receipts survive.
Delivery receipts also survive: their revision IDs become historical opaque IDs,
not live foreign keys. This preserves all spent tokens, entry counts and no-repeat
state. New deliveries require a live revision; a content-free correction notice
may reference a previously delivered revision for that same attempt/destination.

Conflict scope text is redacted and affected resolutions are invalidated. A
payload-free `card_conflict_purge` marker identifies dissolved sets (zero/one
surviving member) and sets needing re-review (two or more). The feature must
surface these states and must not silently treat surviving contradictions as
resolved. The dependency inventory regression must be extended whenever a new
foreign key references card content.

Consent withdrawal and source-generation/suppression updates discard affected
jobs in the same transaction, exercising the same purge path. Materialization
never resets the capture TTL. Reads/search must fence expired/invalid origins
until lazy expiry purge runs. This conservative proposal gives human descendants
no automatic exemption from the original lifetime or suppression. A durable
human-adoption policy would require a separate reviewed contract.

Purge is logical removal from managed serving tables, not physical erasure of
SQLite/FTS pages, WAL, backups, exports or text already delivered. No minimum SQLite
upgrade or unverified secure-erasure claim is introduced by this migration.

V5 review hardening: `hosted_job.created_at` and `expires_at` are immutable admission
identity. Content-bearing delivery receipts and conflict resolutions check live
origin authority against their writer-supplied final `delivered_at`/`resolved_at`
clock value inside the accepting transaction. A content-free backed correction
notice remains allowed after expiry/purge. `card_delivery_reference` preserves
card UUID and revision number (including migrated v4 deliveries) without retaining
card content or requiring live card foreign keys. Display this together with the
full revision UUID so a later correction refers to the entry already shown.

Origin insertion is also a final authority boundary: the origin receipt timestamp
must be freshly sampled after card/revision/index/quarantine writes, and strictly
earlier than the immutable job expiry. Equality or later timestamps abort the
whole materialization transaction, leaving no card, index or origin behind.
