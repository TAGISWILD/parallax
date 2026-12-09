# Proposal: understanding checkpoint contract (v7, transcripts v8, integrity v9)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Status: **proposed — needs all three owners' review before merge.** Roadmap v6 · R1.
Code on this branch implements the proposal so it can be reviewed against running
tests. The understanding migration adds tables; the branch also proposes a separate
v8 transcript migration. Neither is approved for a production-store upgrade.

## What is recorded

One linear chain of agent-authored revisions per task
(`parallax/contracts/understanding.py`, schema `007_understanding.sql`).

| Field | Source | Notes |
|---|---|---|
| goal, summary | author | text or explicit gap (`unknown` / `not_applicable`) |
| claims[] | author | `finding` / `hypothesis` / `refuted`, each with evidence refs (`checkpoint`, `event`, `path`, `command`, `test`, `commit`, `note`) |
| approach | author | chosen approach + rationale (rationale may be a gap) |
| rejected[], failed_attempts[], uncertainties[] | author | each item bounded |
| next_action, next_verification | author | text or gap |
| declared_coverage | author | `whole_task` / `since_parent` / `partial` / `unknown`; never upgraded by the store |
| revision_no, parent_id | store | gapless per task; parent is the previous latest |
| session_id, author (adapter), worktree_id | store | from the writer's session |
| holder_generation_at_commit | store | read inside the write transaction |
| request_seq | writer, checked | must equal the task's latest request revision |
| observed_branch / observed_head | service | read live from the worktree, not from the agent |
| checkpoint_id | store | payload-free carrier checkpoint committed in the same transaction |
| withheld[] | service | field paths replaced by a marker because they matched an exclusion |
| content_digest, created_at, withdrawn_at | store | |

Bounds (proposal values, D6-style decision): 2,000 chars per text, 500 per
evidence ref, 24 items per list, 12 evidence refs per claim, 48 KiB per record.
Empty strings are rejected: missing information must be an explicit gap.

It is *active task understanding*, not a decision card. Promotion to a card is a
separate, later, human step.

## Ownership and stale writes

Every save names what it read: `expected_parent_id`, `expected_generation`,
`request_seq`. Inside one `BEGIN IMMEDIATE` transaction (the same one that
serialises `take_over` and `commit_checkpoint`) the store checks, in order:

1. the session belongs to the task → `not_member`
2. the task is open → `task_closed`
3. the session is the task's current holder → `not_holder`
4. the holder generation matches → `generation_changed`
5. the latest revision is the named parent → `parent_changed`
6. the request revision is the latest → `request_changed`

Any failure raises `StaleUnderstandingError` with the current values and writes
nothing (no revision, no carrier checkpoint). A trigger backstops rule 3 at the
SQL level. A caller-supplied generation is a precondition only, never authority.

**Why a carrier checkpoint.** It moves `task.current_checkpoint_id`, so a
successor continues through the existing P2 `ResumeService.select` +
`LedgerStore.take_over`. There is no second ownership mechanism.

Conflicting explanations stay visible: a successor writes its own revision whose
parent is the predecessor's; both remain, attributed. Nothing is merged.

Retries: a save that supplies an existing `understanding_id` with identical
session and content returns the stored record (`duplicate=True`); different
content under the same ID is a `ConflictError`.

## Privacy

* Before persistence, every text value is checked against the capture defaults
  plus the repository `exclude_globs` (the same matcher delivery uses). Matching
  values are replaced by a fixed marker and their paths recorded in `withheld`.
* At egress, each item is a separate `DeliveryBlock` under a new
  `Field.UNDERSTANDING`, sent through `deliver()`: per-destination approval,
  exclusions again, budget, framing as untrusted data, delivery receipt.
* Approval comes from the private `delivery.toml` or from the person in the app
  (MCP elicitation). A tool argument can never approve.
* Withdrawal removes content permanently and keeps the payload-free row so the
  chain and numbering stay intact. Retention/expiry rules for originals and derived
  summaries still need an owner decision (open question 3).

## Migration, rollback, old writers

* Canonical migration 6 is PR #21 working notes; understanding follows at 7 and
  task-bounded transcripts at 8 and source integrity at 9. `CONTRACT_VERSION` is 9.
* Older clients refuse to write a v9 store (existing v5 §9 rule) — this includes
  the PR #19 capture hooks if they run v5 code against an upgraded store. **Owners
  must decide** whether that is acceptable for the local pilot or whether hooks
  must be upgraded together.
* Rollback = stop using this client and preserve its store. Older clients cannot
  write the newer contract. No down-migration is proposed.
* Not yet covered: `task export`/`import` and backup verification do not carry
  understanding rows (follow-up before any release).

## Fixtures

`tests/parallax/fixtures/understanding/`:

* `discovery_r1.json` — a normal debugging discovery with a finding, a hypothesis,
  a chosen and a rejected approach.
* `changed_hypothesis_r2.json` — the successor refutes the hypothesis, adds a new
  one, records a failed attempt, keeps the old rejected approach and adds one.

`tests/parallax/contract/test_understanding_contract.py` runs both through the
in-memory and SQLite stores, plus every stale-write rule, idempotent retries,
withdrawal, SQL immutability/delete/holder triggers and a two-connection race.

## Open questions for the owners

1. Should a non-holder be allowed to save a *side* revision (visible, never
   current) instead of being rejected? This proposal rejects; side revisions add
   UI and evaluation cost.
2. Should `request_changed` block saves, or only label them? This proposal blocks,
   so an agent must re-read the amended request first.
3. Retention: should understanding follow checkpoint retention (never pruned
   while the task is open) or expire separately?
4. Final numeric bounds (D6).
5. Old-writer behaviour for the PR #19 hooks (see above).

## Current branch integration notes (6 December 2026)

The branch now includes v6 working-note storage, v7 understanding and v8 opt-in transcript capture, app
setup and MCP operations. The installed app capability matrix is a developmental
record; Antigravity IDE loading, attended in-app approval and Codex connection/thread
isolation remain unqualified. Adapter-wide setup consent across versions is a
proposal requiring explicit owner review, not an inherited exact-version approval.
Retention, transcript selection/redaction and scope must be reviewed before release.

**Migration lineage after review:** reserve `006_working_notes.sql` for PR #21's
actual v6 migration. Understanding uses `007_understanding.sql`; transcripts use
`008_transcripts.sql` with a task capture boundary. A frozen real #21 v6 fixture
upgrades with its note retained and all new tables present. Incompatible earlier
#22 v6/v7 experiments are refused before version advancement; preserve such stores
and use their original client until an explicit conversion is reviewed. They are
not silently relabeled, reset, or upgraded as canonical stores. Numbering consistency
is repaired; shared-contract owner approval is still required.

PRISM continuation support is optional. Setup passes the explicitly detected apps
to `prism init` even when the repository lacks agent folders or already has an
index. PRISM's existing hook commands still need `prism` on the apps' PATH; setup
warns with the executable directory rather than assuming GUI processes inherit
the terminal environment.

Preview and accepted continuation include `change_impact`: policy-filtered
suggestions for changed indexed symbols, callers and tests relative to the
understanding's saved Git commit. PRISM must have the saved-base API and an index,
and the commit must exist locally. Missing prerequisites produce an unavailable
result without an implicit scan or fetch. Results use the existing index, omit
untracked files, and never claim suggested tests ran or that the inventory is
complete. This is supporting evidence, not an independently verified conclusion.

R6 real-task measurement remains deferred. The scripted integration test verifies
mechanics only; it is not evidence of saved time, reasoning quality or release
qualification.

## Asu review fixes

- Claude log capture begins after the first task-boundary snapshot (persisted
  `start_line` and `next_line`), excluding pre-existing conversation. Codex late
  linkage skips through its returned Parallax session-ID marker. A truncated log
  cannot reset the cursor to zero and import unrelated earlier content.
- Originating worktree identity/policy is resolved before transcript persistence.
  Current source and destination exclusions are enforced on digest/search delivery.
  An unavailable source policy fails closed.
- A bound app session cannot redirect shared task selection when rejecting another
  task. A rejected new-task request also leaves selection and task creation untouched.
- General installer fixtures use regular files. Symlink behavior has a dedicated
  capability-dependent test; Unix mode assertions do not run as Windows ACL checks.

## Second review: transcript integrity and Windows backups

Migration 9 adds the source file identity (device/inode), consumed-prefix byte
length and SHA-256 digest. Capture parses the same immutable byte snapshot that
it verifies. A replacement file, changed consumed prefix, missing integrity anchor
or concurrent cursor update refuses capture rather than importing new content.
Normal appends remain supported. Existing v8 links retain their stored entries but
cannot capture more automatically: start a new task/session with a fresh boundary.
The migration deliberately does not bless an existing file as the old source.

This verifies local append-only continuity, not provider authenticity. The snapshot
currently reads the log into memory; very large logs still need a bounded streaming
implementation before a production release.

Config backups now use a relative SHA-256 filename derived from the absolute source
path, avoiding Windows drive-qualified paths overriding the backup directory and
avoiding collisions between apps with the same config basename. Runtime Windows
validation still requires a Windows reviewer/runner.

## Third review: withhold unverified legacy captures on reads

Migration 9 preserves v8 transcript rows for explicit recovery but does not
authenticate their origin. The central transcript read query therefore requires a
source with all three integrity anchors before returning any of its rows. This
applies to both continuation digests and reasoning search, including unfiltered
search. Refusing only new syncs was insufficient: v8 may already have imported
unrelated content through a replacement file. The upgrade regression now seeds
such a row in the v8 layout and verifies it remains in SQLite while both delivery
paths withhold it after migration. This changes no schema or existing data.

## Fourth review: continuation consistency and recovery

Preview catches up capture first, then reads the task, understanding revision and
checkpoint selection in one SQLite read snapshot. Its advisory token pins both
checkpoint expectations and the revision ID/withdrawal state. Acceptance checks
that snapshot token before opening a successor session or asking for sharing
approval; a changed selected task cannot bind the successor to the wrong task.
Approval still precedes takeover, whose existing atomic checkpoint/generation
checks remain authoritative.

SQLite snapshot readers compose without committing or rolling back an enclosing
reader's transaction. Approvals, filesystem capture and delivery stay outside the
read snapshot.

After takeover commits, receipt/delivery failures return the committed ownership,
next-save preconditions and a delivery error, without returning unrecorded content
or exception details. A retry verifies the durable handoff and recovers the
continuation response without another takeover. It rechecks sharing approval and
withdrawal and returns current next-save preconditions. Reconnecting requires the
same host-provided session identity; connection-only identity cannot identify a
restarted app conversation. This does not resolve the existing live-app binding
qualification gap. There is no schema migration in this follow-up.

## Fifth review and integration with merged working notes

Main's working-notes implementation (#21, `b74fbf6`) is merged into this branch.
The combined contract retains notes at migration 6 and understanding/transcripts/
integrity at 7–9, and exposes all three independently approved delivery fields:
notes, understanding and reasoning. The combined client remains contract v9.

After user approval, successor session creation and the authoritative takeover
checks now run in one write transaction. A rejected takeover raises before that
transaction commits, rolling back a newly created binding and capture state.
An existing session is preserved. Approval and filesystem capture remain outside
the write transaction; no takeover checks are weakened or silently refreshed.

Continuation responses keep `holder_generation` equal to the generation committed
by that handoff. After delivery, a fresh ownership check sets `ownership_current`
and `current_holder_generation`. `next_save` is null if the successor no longer
holds that exact generation, including if ownership left and returned to the
same session at a newer generation. The response then tells the successor to
preview again. These are observations at the final check; subsequent races still
fail the existing atomic generation/parent checks when saving.

## Sixth review: post-approval checks and delivery freshness

All selection writers (`select_task` and `clear_selection`) and continuation's
final selection check now share a per-worktree advisory file lock. Acquire it
before a database transaction. After approval, acceptance rechecks the small
selection file under that lock and holds the lock through the ownership commit.
Within the ownership transaction it also rechecks the previewed revision's
withdrawal state before creating the successor binding. A changed selection or
withdrawal rejects the stale preview without changing ownership or binding.
No approval prompts, subprocesses or filesystem scans run while these locks are
held. Selection coordination applies to cooperating Parallax writers.

Response construction records parent/request preconditions in one read snapshot.
After delivery, another coordinated snapshot checks selection, ownership, latest
parent and request sequence. Changed state sets `reread_required` and withholds
`next_save`, even when the same successor still owns the same generation. Reread
understanding, then retry the token to obtain fresh preconditions. If the final
check itself fails, report committed ownership with unknown current state and no
save preconditions, rather than an ambiguous internal error. These checks describe
state at the final snapshot; subsequent writes remain guarded by atomic save
preconditions. No schema migration is added.

## Native repository context (follow-up, no PRISM changes)

Parallax setup builds a bounded local Python AST / JS/TS Tree-sitter symbol index
under `PARALLAX_HOME/repository-context/<worktree-id>.json`, outside the checkout.
It stores names, locations, digests and static call targets, never source bodies
or literals. Current path exclusions apply before reads and serialization,
including references into excluded modules, and again when loading older metadata
and delivering impact. `--no-context` skips it; the old `--no-prism` option is a
compatibility no-op. Setup never invokes or changes PRISM. Existing PRISM anchor
versions become `stale_parser`; native anchors carry the installed grammar version.

`parallax context refresh` explicitly rebuilds it; `context status` shows coverage.
Continuation compares the predecessor's full saved local commit with tracked and
untracked current files and reports changed definitions, bounded callers and
suggested tests. It never fetches or rescans the whole repository during resume.
Missing objects, syntax errors, unsupported files, unavailable policies and byte /
file / time limits produce unavailable or unmapped results. Suggested tests are
not test results. Edges come from the last explicit index and may be stale.

Coverage: Python definitions, classes, methods and ordinary imports; JS/TS
functions, arrow-function declarations, classes, methods and relative named /
namespace imports. Dynamic dispatch, assigned aliases, default exports, runtime
loading, package-manager resolution and other languages are not inferred. The
index is advisory, not the architecture's ground truth. Scanning is not an atomic
filesystem snapshot. POSIX traversal rejects symlinks, hardlinks and special files;
Windows reparse-point checks still have an unqualified directory-swap race. The
index uses existing worktree identity and introduces no ledger migration.

Pinned upstream dependencies: tree-sitter 0.25.2, tree-sitter-typescript 0.23.2,
tree-sitter-javascript 0.25.0 (MIT). No PRISM code, package or modified API is needed.

## Independent review: tool-payload privacy

Transcript ingestion now narrows tool capture to activity metadata. Raw tool
arguments are replaced before persistence, and all raw tool results are withheld
by default, regardless of exclusion matching, call/result correlation, or sync
boundaries. Tool names are bounded and sanitized. Existing raw tool results are
excluded from normal reads; existing raw tool calls are rendered as activity
markers. Text search does not query legacy tool-call payloads, preventing a
secret-membership oracle even when only a metadata marker would be returned.

This avoids guessing that output is safe merely because it omits a file path.
The original legacy rows remain private recovery data; they are not silently
purged. Agent-authored user/assistant/reasoning text still follows explicit capture
consent and path exclusions; this is not universal secret detection. No schema
migration or expansion of capture consent is included.

### Capture revocation and local deletion

Capture consent is rechecked for the originating adapter before every transcript
read, including search and continuation digests. Removing, emptying or corrupting
the consent file suppresses existing captured text as well as new imports.
Agent-authored understanding has its separate sharing/withdrawal policy.

`parallax understanding forget --session ID --yes`, `--task ID --yes`, or
`--all --yes` deletes captured entries and source links atomically, retaining a payload-free
forgotten-session tombstone in the existing source table. `--all` is
restricted to the currently registered repository, including its closed tasks.
It retains payload-free checkpoint/delivery receipts and never deletes app logs.
Forgotten sessions cannot capture again; new sessions follow current consent. Revoke
capture too if new sessions should not import. The command does
not silently alter consent or erase another repository. No periodic retention or
universal secret detection is claimed by this prototype.

The local forget command enables SQLite secure-delete and attempts a truncating
WAL checkpoint after logical deletion. It reports a busy checkpoint separately.
This reduces ordinary database residue but is not forensic erasure: existing
backups, snapshots, storage remapping and original app logs remain outside scope.

Graph exclusions deliberately reuse the conservative delivery matcher. It can
withhold ordinary names that contain sensitive path fragments (for example
`secrets_util.py`); absence from the graph never proves absence of code or tests.
Python imports with a leading `src.` resolve against uniquely indexed symbols;
ambiguous duplicate module identities are omitted rather than guessed.
