# P2 · Handoff and local ops

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

| | |
|---|---|
| **Owner** | Atharva |
| **Wave** | 1 (weeks 1 to 3); optional A2 slices after M1 |
| **v5 stage** | A, handoff half; A2 (optional) |
| **Branch prefix** | `p2/` |
| **Status** | Merged (S01–S10 in #4 to #10). Hosted unit matrix green. A real Codex to Claude Code handoff of one synthetic task, with negative, ownership, stale-checkpoint and privacy cases, was run and recorded on 2026-12-09 ([evidence](../../docs/evidence/m1-real-task-demo.md)); it is not scored. Owner approval of the M1 gate, the scored real-task comparison and a review of that demonstration are pending. |

## Goal

A developer whose agent stopped (rate limit, crash, switch) runs one command and gets an exact, honest picture of where the task stood and how the current checkout differs from it, then hands the task to another agent atomically. Also: everything a local tool needs to survive real machines (backup, export, retention, disk-full, diagnostics).

The MVP is **descriptive**: it explains observed state and never claims to restore files (v5 §4). Restoring edits is the optional A2 work at the end of this doc.

## Source of truth in v5

§1, §3 (task/attempt, handoff, optional edit artifact), §4 "Resume transaction", "Descriptive and recoverable handoff", worktree isolation, §5 (delivery policy, untrusted rendering), §9 (local storage and operations), §11 `A ·` and `A2 ·` fixtures, §12 (first demonstration).

## Read before coding

- `docs/parallax/01-contracts.md` §3 (records, `LedgerStore`, `TakeoverRequest`, `Comparison`)
- `parallax/contracts/store.py` (`InMemoryLedgerStore`, your fake until P1 S03 lands)
- `prism/cli.py` and `docs/cli.md` (CLI style: Typer + Rich; match it)
- `prism/hooks/runner.py` `session_start` (where a session-start notice can be delivered)

## Owned paths

`parallax/handoff/`, `parallax/artifacts/`, `parallax/ops/`, `parallax/cli.py`, the `prism resume` alias in `prism/cli.py`, `tests/parallax/unit/{handoff,artifacts,ops}/`.

## Provides / consumes

- **Provides:** `handoff.resume.select(task_id) -> Selection`, `handoff.resume.take_over(selection, successor) -> TakeoverOutcome`, `handoff.compare.compare(source_obs, dest_obs) -> ComparisonReport`, `handoff.render.render(packet, budget) -> RenderedHandoff`, `handoff.delivery.deliver(destination, blocks, budget) -> DeliveryResult` (P4 reuses it), the `parallax` CLI, ops commands.
- **Consumes:** `LedgerStore` (fake, then P1's SQLite), `observe.observe_worktree` (P1 S10; use a stub that returns `UNAVAILABLE` until then), adapter `render_delivery` (P1 S06 to S07).

---

## Slices

### S01 · Selection and takeover service  [x]

- `handoff/resume.py`:
  - `select(task_id, checkpoint_id=None) -> Selection` shows: source session, latest checkpoint (the source tip), the chosen checkpoint, holder generation, and post-handoff activity from older sessions.
  - `take_over(selection, successor_session_id) -> TakeoverOutcome` calls `store.take_over` once. On `tip_advanced`, return a refreshed selection offering the latest checkpoint or the explicitly chosen older one; the caller must choose again. On `generation_changed`, require a fresh selection. **Never retry a takeover blindly** (v5 §4 step 3).
- Late events from the old session stay in its history and are listed as post-handoff activity; they never move the successor's pointer (step 4).
- **Tests (against `InMemoryLedgerStore`):** checkpoint 13 arrives after selecting 12; competing takeover; delayed hook after takeover.

### S02 · Checkout comparison  [x]

- `handoff/compare.py`: compare the selected checkpoint's source observation with a fresh destination observation, **including when both are the same worktree** (v5 §4 step 5).
- Per path and area: `SAME`, `CHANGED`, `MISSING_IN_DESTINATION`, `NEW_IN_DESTINATION`, `UNKNOWN`. Index and working-file differences are reported separately. Any side that is `PARTIAL`, `UNSTABLE` or `UNAVAILABLE` makes affected comparisons `UNKNOWN`, never `SAME`.
- In shared-worktree mode, attribution of intervening changes is `unknown` unless the store proves which session made them.
- **Tests:** table-driven comparisons over synthetic observations; same-worktree intervening edit; partial source observation.

- Implemented locally in `handoff/compare.py`, stacked on S01 commit `27a2599`; review/merge pending. This pure function performs no filesystem reads or writes and makes no task-ownership inference.
- Observation inventories are sparse (P1 S10 records changed/untracked paths). An absent entry means `UNKNOWN`, even with a stable observation. `MISSING_IN_DESTINATION` and `NEW_IN_DESTINATION` require an explicit `EntryStatus.MISSING` on the corresponding side. Matching digests mean matching recorded content, not identical file modes or environment.
- `ComparisonReport` keeps HEAD, index fingerprint and captured working fingerprint comparisons separate from per-path/area content comparisons. `has_changes` and `has_unknowns` may both be true. Never treat an empty path list alone as a clean or fully compared checkout. Repository identity and delivery policy remain caller responsibilities.
- Partial, unstable, unavailable, omitted-entry or changing-HEAD observations conservatively invalidate every comparison because v2 has no per-area completeness map. Hidden/excluded paths stay hidden; opaque path tokens are not exported or used to establish cross-worktree equality. Duplicate keys, unusable entries, incompatible digests and contradictory sizes remain unknown. Case is preserved.
- S02 review corrections: the working fingerprint is comparable only against an equal index and fully covered, readable, unambiguous entries (or explicit absence). Hidden, excluded or unusable content blocks this comparison. An equal aggregate cannot override contradictory or unpaired path evidence. `working_fingerprint=SAME` is not an independent whole-filesystem equality guarantee.
- Excluding a path on either side hides it across every area, including case-folded variants conservatively for privacy. Content identity retains native case. Hidden rows follow all visible rows in an order based only on public attributes; original alphabetical positions do not survive.
- Reusing one observation ID adds `same_observation` and makes all path, HEAD and fingerprint comparisons `UNKNOWN`; it is not fresh destination evidence, even when separately loaded. An older destination adds `destination_predates_source`, and intersecting capture intervals add `observations_overlap`. These time checks are sanity warnings only, not proof of filesystem order or freshness. Consumers must honor `has_unknowns` and limitations.
- PR #5 review corrections: when either observation withholds a path behind an opaque token, any name disclosed only by the other observation is withheld too (`exclusion_unresolved`, limitation `hidden_paths_unresolved`), because a token cannot be matched to a name. One-sided `MISSING` decisions now require a valid digest on the present side; otherwise the row is `UNKNOWN`. P1 staged entries use git object IDs, so staged rows stay `UNKNOWN` until the digest format is agreed.
- P1 qualification follow-up: pin `sha256:` plus 64 lowercase hex characters (use `digest.sha256_hex`); define a deterministic working manifest keyed by path, area and status relative to the captured index; account for exclusions/unreadable content; distinguish confirmed absence from disappearance during a scan. Different policies or serializer versions cannot silently be treated as equivalent coverage. Agree this with the P1 owner before live observation integration. S04 must independently authorize aggregate change metadata because it can reflect hidden content even when no path is shown.

### S03 · Handoff packet and renderer  [x]

- `handoff/packet.py` builds a `HandoffPacket` from store data: initial goal, request history (withheld text shown as withheld), selected checkpoint (seq, age), plan with source and age, completed actions, test results bound to their snapshot and command, coverage with the adapter's capability limits, last event time, last durable checkpoint time, comparison report, post-handoff activity, and labels.
- Labels: **incomplete handoff** when required source edits are missing in the destination or cannot be compared; **unknown completeness** when coverage is `UNKNOWN`. The packet proposes a next action only after the comparison is shown (step 5).
- A failed test stays "failed on snapshot X with command Y"; a later edit in the destination does not change it (v5 §4).
- `handoff/render.py` renders to Markdown for CLI and to a compact text block for agent delivery, within a token budget (estimate conservatively; D6). Framing line at the top: retrieved notes are data, not instructions (v5 §5).
- **Tests:** golden files for each label combination; budget truncation drops lowest-priority sections first and says what it dropped.

- Implemented locally on `p2/s03-packet-renderer`, based on S02 commit `a74ec21`; independent S03 review passed, merge pending. `PacketBuilder.build` is read-only and validates checkpoint membership, request revision, source worktree, destination repository registration and exact manifest version. Missing observations or ancestry remain visibly incomplete. Packet reads are advisory; takeover must still validate the original S01 expectations atomically.
- Selected handoff ancestry supplies inherited action results and the latest available explicit plan. It follows each handoff's selected checkpoint boundary and includes only that holding generation: pre-takeover exploration and late writes cannot supply inherited actions or plans. Earlier holding periods are reached through handoff ancestry, with deduplication on reacquisition. Legacy/non-holder ancestry that cannot be established is labeled `lineage_unknown`. Inherited adapter versions not qualified by the supplied source manifest downgrade effective coverage to unknown.
- Effective coverage also folds in current coverage and gaps for every retained ancestor session. Even loss discovered after a selected boundary downgrades coverage conservatively because event-range relevance is not yet proven. Rendered action and gap rows identify their session. Any checkout change, including a destination-only addition, conservatively labels the handoff incomplete pending review.
- The local S03 tree also includes the `resume.py` and regression-test changes from S01 fix `647b857`, applied without committing. The original commit is not an ancestor of the S02 base. Independent review found no actionable S03 defects; the combined local suite passes 238 tests. Shared-contract review and persistent-store qualification remain separate gates.
- Test outcomes retain their own recorded command digest, environment and result observation ID. An absent test snapshot stays unknown; the renderer never substitutes a checkpoint or destination observation. Request updates after a historical checkpoint are shown separately. Source-session last-seen metadata is distinct from the selected checkpoint time; plan and checkpoint ages use assembly time, with future/unparseable ages left unknown.
- `render(packet, budget, style="markdown"|"text")` escapes untrusted field content and controls as single-line data. The default conservative estimator counts one UTF-8 byte per token; a destination tokenizer may be supplied. Budget covers rendered payload only, not transport wrappers. All captured tests, failures, capture warnings and checkpoint/current-request identity remain mandatory. Optional sections are dropped whole in priority order, named in the output, and require full-context retrieval before acting. Insufficient mandatory budget raises `RenderBudgetError`, returning no unsafe fragment.
- PR #6 review correction: P1's `build_draft` copies the session's latest plan into every checkpoint, so a holder's checkpoint can carry a plan recorded while that session was only exploring. The packet locates the plan's `PLAN_UPDATED` event and compares its position with the session's checkpoint boundaries, not clocks: a plan covered by the session's last checkpoint before its holding period is excluded (an older lineage plan is used instead); one recorded after the period's first checkpoint is `established`; anything else is `uncertain` and labelled `plan_provenance_unknown`. Only the latest plan event inside the checkpoint's own captured range can explain its plan (a later identical event cannot), and a checkpoint committed by a non-holder is never `established`. Tests use the real P1 draft builder.
- Golden fixtures cover the four combinations of matching/incomplete checkout evidence and contiguous/unknown capture. Tests additionally cover withheld/new requests, historical checkpoints, inherited failures/plans, missing ancestry, cross-repository rejection, stale selections, closed tasks, distinct test outcomes, unknown result snapshots, clock anomalies, budget boundaries and escaped Markdown/control content.
- S03 performs local assembly/formatting only. S04 must apply field approval and exclusions before agent/provider delivery; packet contents and aggregate comparison metadata are not implicitly approved for egress. Other-session activity is the snapshot carried by selection, not a claim of live presence. SQLite and real-adapter qualification remain later gates.

### S04 · Delivery policy  [x]

- `handoff/delivery.py`: a destination is (adapter, provider, delivery point). Each destination has an approved field set. Exclusions are applied again before egress (v5 §5). Unsupported automatic delivery falls back to CLI output or an MCP lookup.
- Delivery records (destination, packet digest, time, token estimate) are written locally for evaluation.
- Default for session start (decide with the team, record in `decisions.md`): deliver only a one-line notice ("Task X was interrupted at checkpoint N; run `parallax resume`"), and deliver the full packet only after an explicit `parallax resume`.
- **Tests:** a field not in the approved set never reaches the rendered output; excluded paths stay hidden at egress.

- Implemented locally on `p2/s04-delivery-policy`, stacked on reviewed S03 commit `7b26126`; review/merge pending. No shared-contract, hook, feature-flag or transport changes. These APIs stay inert until explicitly invoked. `deliver(destination, blocks, budget, ...)` prepares output; it never transmits, calls a model, takes over a task or treats a formatter result as delivery acknowledgement.
- `Destination` pins adapter, provider, delivery point and adapter version. Each call receives a fresh immutable `Approval`; absence, withdrawal or any destination mismatch denies every payload field. Construct destinations from trusted current runtime/provider configuration, never from captured packet text. Prepared results must not be queued or reused as durable authorization; invoke policy at the actual output boundary. S05 owns approval configuration and CLI wiring; P1/P3 own live provider identification and adapter qualification.
- `packet_blocks` explicitly maps packet data to the fields below. Only trusted local producers choose field labels; notes cannot grant themselves a class or approval. New payload classes need new named approvals. There is no whole-packet serialization shortcut, raw transcript field or automatic request-text permission.

| Approved field | Permitted content |
|---|---|
| `task` | Task ID and state; no goal |
| `checkpoint` | Selected checkpoint ID/seq/request revision, session, holder/generation, pointer expectations and capture age/time |
| `goal` | Explicit task goal text |
| `requests` | Retained request revisions, kinds and their stored text (null stays withheld) |
| `plan` | Explicit plan, source, checkpoint, capture age/time and its provenance (`established`/`uncertain`), carried in the block so it does not depend on `labels` approval |
| `actions` | Non-test actions, outcome, target and source session/checkpoint/observation |
| `tests` | Test actions with outcome, command digest, program, scope, environment, exit code and original result observation (null is never substituted) |
| `capture` | Coverage, lineage availability, last-seen/durable times, capability limits and session-attributed gaps |
| `paths` | Visible per-path comparison rows; no hidden rows, opaque path tokens or hidden row counts |
| `comparison` | HEAD/index/working aggregate comparisons, observation IDs/times, change/unknown indicators and limitations; this can reveal hidden-content changes |
| `labels` | Derived handoff state, including capture/comparison uncertainty; this can disclose facts about otherwise withheld fields |
| `activity` | Other-session checkpoint IDs, sessions, seqs and late/uncertain/non-holder classification at selection |

- Egress unions caller exclusions with capture defaults. Each glob is normalized independently: Unicode NFC before case-folding, backslashes/repeated separators, leading `/` or `./`, interior `.` and literal-parent segments have canonical forms. Empty/root-escaping patterns and parent traversal following a wildcard segment are rejected before packet evaluation or formatter calls. The same Unicode NFC matching projection is used for block text/dependencies, preserving original spellings in rendered data. Matching is conservative glob substring search; `**/` also matches zero directories, and a trailing `/**` also matches the directory itself, as in `capture.policy.glob_match` (so `build/**` hides a bare `build`, and over-hides words such as `rebuild` in prose). Brackets are matched under both readings: literally, as capture does, and as an fnmatch character class. These are local S04 semantics, not full gitignore syntax; agree capture/egress syntax with P1 in a reviewed contracts change before live wiring.
- Block text is never normalized as one filesystem path. Any text or declared path dependency containing parent-traversal syntax (`../` or `/..`) suppresses the whole block, including associated results/digests, even for public paths. This deliberate over-hiding avoids ambiguous path boundaries, filenames with spaces and cross-item cancellation in serialized prose. Interior `/./` is collapsed locally without removing other segments. Ordinary exclusion matches also suppress the whole block. Excluded data is not represented by a content-dependent hash or count. This is not a secret detector or a guarantee about obfuscated/encoded references; path globs do not replace consent for approved text classes.
- Session-start delivery is always one notice line, even if the caller sets `explicit_resume=True`. Other calls also default to notice-only. Task ID and checkpoint sequence appear in notices only when both fields are approved; otherwise the notice is generic. Notice identity is validated, and it says a checkpoint is saved without inferring an interruption. Team decision D17 records this implementation default as a proposal, not an agreed launch decision.
- Explicit resume renders only approved, non-excluded blocks, framed as untrusted data and an incomplete policy-filtered excerpt. All approved tests, capture warnings, request revisions, labels and checkpoint metadata survive budget reduction; explicitly required failure blocks do too. Privacy filtering takes precedence, so a withheld outcome is unknown, not a passing result. Optional blocks drop whole with a mandatory retrieval warning. Insufficient safe budget raises `RenderBudgetError` before any formatter call or receipt. Values use S03's escaped literal rendering. The default estimate is UTF-8 bytes; callers may supply a destination tokenizer.
- Automatic hook output requires an exact pinned manifest with `delivery[point] == "yes"` and an interpretable limit (`N bytes`, `N chars` or `N tokens`). Both the final wrapper and payload must fit the requested budget, and the wrapper must fit the manifest limit. Unknown qualification/limits, unsupported output, formatter errors and oversized wrappers fall back to CLI/MCP using the same filtered payload. Fallback does not authorize another provider. A formatter exception records only `formatter_error`, distinct from unsupported delivery, with no exception text.
- `LocalDeliveryLog` appends payload-free JSONL receipts to a caller-supplied path in the configured app-data directory (outside checkouts). It creates every missing directory component with mode 0700, checks the final directory by descriptor, and opens the receipt file relative to that held descriptor. It requires an owner-only final directory/file, refuses symlink directory components, and rejects non-regular files/hardlinks. Existing ancestor permissions are preserved. It flushes receipts before returning output. Receipts contain destination, sanitized payload/output digests, preparation time, final-output token estimate, route and `prepared` status; they never claim emission or receipt. Logging failure returns no output for emission. On Windows, which has no `dir_fd` or `O_NOFOLLOW`, the log relies on the profile ACL like the store root, refuses symlink/junction components and linked or multiply-linked receipt files, and cannot exclude a swap between those checks and the open. Persistent-store integration and receipt retention remain S07/S08 work.
- Tests cover each denied field, destination changes, withdrawal across calls, notices without packet evaluation, path/prose/dependency exclusions and glob edge cases, separately approved aggregates, test provenance, fallback qualification and wrapper limits, escaped content, safe budget floors and private payload-free receipt files. S04 review corrections add multi-item/prose traversal bypasses, normalized configured-pattern aliases, ambiguous-pattern rejection, conservative public-traversal withholding, distinct formatter failure reasons, nested directory modes, ancestor symlink rejection and a directory-replacement race. Independent review closed the original exclusion bypasses and verified the receipt hardening. Unicode NFC/NFD matching regressions were added after the follow-up finding; final re-review pending.

### S05 · `parallax` CLI  [x] (local implementation; independent review and live gates tracked below)

Typer app in `parallax/cli.py`, Rich output matching `prism`:

```
parallax repo register [PATH] [--shared-worktree]
parallax task start "GOAL"           # creates task + attempt, selects it for this worktree
parallax task list | select ID | status [ID] | amend "TEXT" | replace "TEXT" | retry
parallax resume --session ID [--task ID] [--checkpoint ID] [--yes]
parallax handoff show [--task ID] [--json]
parallax worktree new NAME [--from BRANCH]   # git worktree add, registered, for concurrent agents
parallax status                      # capture state, selected task, coverage, last event, last checkpoint
parallax doctor [--share]            # diagnostics (S08)
```

- Resolve the configured app-data directory through trusted local configuration before supplying the receipt-log path. S04 refuses symlink directory components, including unresolved temporary-directory aliases. Keep this refusal in the logger; S05 should turn path/permission failures into a clear local diagnostic without emitting an unlogged delivery block.
- `resume` flow: select → fresh observation → provider-filtered preview on stderr → confirm → exactly one atomic takeover → approved block on stdout. Failed/declined takeovers leave stdout empty. Private approval changes during confirmation require a new invocation; raw local rendering never bypasses egress approval. A real successor session is required via `--session` / `PARALLAX_SESSION_ID`. Stale selection exits 4 with no automatic retry; committed store mutation with failed capture-selection metadata exits 3 and gives a repair instruction.
- `task amend` versus `task replace` keep the ordered request history; ambiguous follow-ups keep the text and an `AMBIGUOUS` mark (v5 §4).
- PRISM already uses `prism resume` to unpause. The compatibility bridge in its separate repository therefore uses `prism resume --handoff ...`; plain resume keeps its existing meaning. Both packages must be installed together.
- Other phases register their subcommands from their own modules (`parallax/cards/cli.py` etc.) with one line here.
- **Tests:** `typer.testing.CliRunner` for each command; exit codes; `--json` output schema.

### S06 · Isolated-worktree guidance  [x] (local implementation; independent review and live gates tracked below)

- `parallax task start` in a worktree that already has an active task held by another live session warns that concurrent editing should use `parallax worktree new` (v5 §4: separate worktrees are the default).
- Explicit shared mode prints, once per session, that files and the index are shared, that attribution may be unknown, and that handoff generations do not fence filesystem writes. It also reminds about external resources (test databases, ports).

### S07 · Switch to the SQLite store (M1 integration)  [x] (local implementation; independent review and live gates tracked below)

- After P1 S03 merges: run the whole P2 suite against both stores (parametrised factory), plus multi-process takeover tests on SQLite.
- Wire `observe.observe_worktree` from P1 S10 in place of the stub.
- Carry forward S01 review requirements: reject v1 writers after upgrading, apply each migration once under one explicit exclusive transaction, and exercise atomic source-tip/current-pointer/generation checks with multiple processes. SQL migration tests and the in-memory reference are not evidence that a persistent implementation already meets these requirements.

### S08 · Local operations  [x] (local implementation; independent review and live gates tracked below)

- `ops/backup.py`: consistent backups using SQLite's online backup API, never a raw file copy (v5 §9).
- `ops/export.py`: `parallax task export ID > task.pxl` and `parallax task import task.pxl`. Import creates a **new task lineage** with `parent_task_id` and provenance; it never claims to revoke the source machine's holder (v5 §4).
- `ops/retention.py`: age and size retention per D6; pinned handoffs (`parallax handoff pin`) are never pruned silently; long-lived readers do not block maintenance forever.
- `ops/diskfull.py`: on `SQLITE_FULL` or low free space, stop optional ingestion, keep explicit mutations reporting failure clearly, never discard required history to make room (v5 §9).
- `ops/doctor.py`: local counters (hook latency, capture uncertainty, dropped events, storage growth) and a diagnostic summary safe to share: no prompt text, private titles, source paths or command output.
- Corruption: document and test a manual-resume path that does not claim lost history was recovered.

### S09 · Acceptance fixtures owned by P2  [x] (local implementation; independent review and live gates tracked below)

In `tests/parallax/acceptance/`:

- `A · Delayed hook after takeover`
- `A · Checkpoint 13 arrives after selection of 12`
- `A · Shared-worktree intervening edit`
- `A · Concurrent editing`
- `A · Two offline machines resume one task`
- `A/A2 · Disk full, corruption, migration, old writer` (ops side, with P1)

### S10 · First demonstration script  [x] (local implementation; independent review and live gates tracked below)

`scripts/parallax_demo.md` (step list) and `tests/parallax/acceptance/test_v5_s12_demo.py` that automates v5 §12 with fixture-driven adapters: one task in adapter 1, staged edit, untracked file, failed test; shared-worktree unrelated task in adapter 2 that modifies and restages the same file; resume; show both histories, the selected checkpoint, the original failed result, current differences and attribution uncertainty; then the separate-worktree workflow. Repeat with a forced scan limit and a capture failure. Record the live run with Dhruv for M1.

---

## Optional A2 · Recoverable edit artifacts (after M1, own gate)

A doesn't depend on any of this. Start only after M1 is recorded.

### S11 · Artifact capture  [ ]

- `parallax handoff save-edits [--include-untracked PATH...]` creates a private artifact: base tree, staged patch (`git diff --cached --binary`), unstaged patch (`git diff --binary`), explicitly selected untracked files, manifest with digests, exclusions and a retention deadline. Exclusions apply; unsupported entries are listed as omissions.

### S12 · Artifact import  [ ]

- Validate repository and base identity, paths (no absolute paths, no `..`, no symlink escape), digests and conflicts; show a preview; require an explicit `--apply`. Staged and unstaged stay distinct. No silent overwrite, no executable hooks during import.

### S13 · A2 fixtures  [ ]

- `A2 · Artifact with conflicts, symlink escape, binary and exclusions`, plus restore tests. Gate M1b.

---

## Phase gate (contributes to M1)

- All P2-owned `A ·` fixtures pass on both store implementations.
- `parallax resume` works with the server disconnected and no model configured.
- v5 §12 demonstration runs end to end, including the forced scan limit and capture failure variants.
- P3's scoring shows the primary metric improves against both baselines within the frozen margins (Dhruv records).

## Out of scope

Cards and card delivery (P4); anything networked (P6); global cross-machine ownership (deferred by v5).

## Notes for the next slice

<!-- Each PR appends one or two lines here. -->

- S01 (5 Dec 2026): `ResumeService` is implemented against the proposed contract v2 in `contracts/atomic-checkpoint-ownership`. The merged v1 baseline is not sufficient to close the different-holder checkpoint race. Do not merge this feature before the separately reviewed contract dependency.
- S02 must distinguish commit-time ownership from filesystem authorship. New attributed checkpoints can be classified without wall clocks; legacy rows with NULL ownership remain uncertain. SQLite implementation and multi-process qualification remain S07; no milestone gate is claimed by these in-memory tests.

### S01 review corrections and consumer requirements

- Every selection records the observed task pointer, holder identity, holder-session tip and generation separately from the chosen source. `take_over` submits `expected_current_checkpoint_id` in addition to source-tip and generation expectations. The proposed store checks all three under its atomic lock, including explicit historical selections. Re-reading the pointer before mutation would not be an adequate substitute.
- A pointer mismatch returns `current_checkpoint_changed`, changes no state and sets `fresh_selection_required=True`. The caller must start selection again. The earlier `requires_checkpoint_choice` workaround has been removed: reselecting an explicit historical ID could not close the subsequent race.
- Selecting the holder's observed current checkpoint pins its source-tip expectation to that checkpoint, even when the ID was explicit. Source advancement during the read cannot silently turn a current selection into a historical one.
- A tip-advanced refresh never adopts a new holder generation. It also cannot silently adopt a different holder's advanced pointer. A source-holder advance can offer an explicitly reviewed older/latest choice. No store mutation is retried automatically.
- Consumers must honor `fresh_selection_required`, show `holder_tip` (the holder's latest checkpoint in its current tenure only; `None` until it commits after reacquiring) beside source provenance, and check `source_tip_is_late` / `source_tip_is_uncertain` before labeling the source tip. `source_tip_is_late` means post-handoff non-holder capture; it does not prove when an action ran or who authored a file edit.
- Proposed v2 checkpoints record `holder_generation_at_commit` and `holder_session_id_at_commit` from the task inside the append transaction. A non-holder checkpoint is post-handoff activity only if its session held an earlier generation. Capture by a session that never held (for example a successor before its takeover) goes to `other_non_holder_activity`, not late. If no checkpoint names the generation-0 holder (legacy history), such captures stay uncertain. Normal holder work remains normal across reacquisition, clock steps, and the A→B→C chain. Legacy/imported records without attribution stay uncertain; never reconstruct ownership from timestamps or session sort order.
- A refresh read failure preserves the original failed store result and returns `refresh_error`, with fresh selection required. Missing active/explicit checkpoints produce `NotFoundError`. Classification no longer depends on retained handoff-tip records, so pruning an irrelevant old tip does not prevent an otherwise valid current selection.
- Contract proposal: `/Users/mrtag08/Projects/parallax-contracts-v2`, branch `contracts/atomic-checkpoint-ownership`. This S01 worktree includes matching dependency files for integration testing only. Keep the contract changes in their own review, obtain all three owners' approval, merge them first, then base the S01 feature change on that result. No approval or merge is implied by local green checks.

## Kickoff prompt (first session of P2)

```
Read docs/parallax/AGENTS.md, then docs/parallax/phases/P2-handoff-and-local-ops.md,
then docs/parallax/01-contracts.md §3. Skim v5 §4 "Resume transaction" and §11.
Read parallax/contracts/store.py; InMemoryLedgerStore is your store until P1's SQLite
store is on main.

We are on slice P2 · S01. Restate its goal, files and done-when criteria, then build
handoff/resume.py with tests for: checkpoint 13 after selecting 12, competing takeover,
and delayed hook after takeover. Never retry a takeover blindly. Run ruff, mypy and
pytest tests/parallax before each commit, then tick S01 in the phase doc.
```


### S05–S10 implementation notes (5 Dec 2026)

- Batch base: merged S04 and deterministic observer-budget tests (`d262fd6`). Implementation branch: `p2/s05-s10-local-ops`, independently reviewed with both actionable findings fixed and rechecked, submitted for owner review; no milestone gate is claimed by checked implementation boxes.
- S05: one new direct dependency, Typer (Rich comes through Typer); P4 argparse card commands retain their existing behavior behind a bridge. JSON uses schema version 1 and escapes control characters. Exact private user approval comes from app-data `delivery.toml`; repo config cannot grant it. Session binding is explicit and validates the task, worktree and current attempt. `task replace` records request intent; only `task retry` starts a new attempt, per the current contract.
- S06: shared warning once per session, advisory other-holder warning without claiming liveness, safe worktree slugs and checkout-hook suppression. Registration failure preserves the new Git worktree and explains manual repair.
- S07: handoff/resume/packet/delivery fixture suites exercise both memory and SQLite stores. SQLite takeover is additionally tested with competing spawned processes and separate-process source/current-pointer advances. CLI uses the actual P1 observer. P1 staged content currently uses `git:` object IDs, so S02 SHA-256-only staged content rows remain UNKNOWN while an index fingerprint change is visible. P1/P3 must qualify digest/manifest semantics; provisional manifests remain unqualified.
- S08: online backup includes WAL and is integrity checked/deadline bounded/no overwrite. Export uses a temporary online snapshot to avoid nesting the store's read transactions or holding the source WAL during rendering. Bounded versioned descriptive archives reapply exclusions; import creates a fresh task with an abandoned unverified-parent stub and unknown ownership/coverage, never source revocation, local foreign-ID binding or file restoration. Full descriptive history stays in a private sidecar. Core-ledger backups do not include config/receipts/pin/import sidecars.
- S08 retention is intentionally conservative pending D6 agreement: bounded 10k old-event batches on closed, non-checkpointed sessions only, loss marker and coverage downgrade in the same transaction, every checkpoint/handoff retained, no implicit VACUUM. Pins are advisory metadata and their loss cannot cause checkpoint pruning. Large optional sidecars/receipts need explicit owner archival; no silent deletion to meet a cap. P1 handles hook SQLITE_FULL; the P2 low-space guard is for optional maintenance. Doctor opens read-only and shares counts/storage/coverage/integrity only; persisted hook-latency statistics are unavailable, not fabricated. Recovery instructions preserve the damaged database and only promise the verified backup snapshot.
- S09: `test_a_p2_handoff_boundaries.py` covers delayed hooks and checkpoint 12/13 on both stores, and independent imports/resumes on two offline stores. P1's `test_a_a2_disk_full_corruption_migration_old_writer.py` covers storage-side safety; P2 ops and CLI tests add backup/import/retention/full-disk/diagnostic behavior and corruption recovery guidance. Process race tests live under unit/handoff. P3 owns the final acceptance registry mapping.
- S10: `scripts/parallax_demo.md` and `test_v5_s12_demo.py` exercise both real normalizers with synthetic payloads, staged/untracked state, original failed result, unrelated shared-worktree restaging, fresh comparison with unknown authorship, takeover, separate worktrees, scan limits and capture-loss gaps. The live run with Dhruv, recorded fixtures, evaluator and scorecard freeze remain M1 requirements. S11–S13 remain gated on recorded M1.

- Independent review: Claude Desktop used scratch probes only. Fixed stdout output before a failed takeover and invalid-session consumption of the shared warning. Its follow-up found no further actionable defects; successful delivery, both stale-takeover modes, withdrawal during confirmation and invalid-session handling were independently reproduced. Interactive preview/recheck each logs a prepared receipt, never a received delivery. Remaining staged-digest, provisional-adapter and live-M1 gates are unchanged.

- Final local validation: **947 passed, 1 skipped** (optional PRISM symbol-parser module absent from the standalone P2 environment), network blocked. Ruff check/format and strict source/test mypy pass for darwin/linux/win32 targets. Actual Windows/Linux runtime validation is tracked by this batch’s PR CI. In a separate combined-package environment, PRISM's 9 existing CLI integration tests plus 3 new handoff-bridge tests pass; its changed CLI passes Ruff/format/mypy. The final batch also tests honest committed-but-selection-failed exits and manual recovery from a verified snapshot without resurrecting later history. `AGENTS.md` remains present/untracked; the malformed inherited ignore line was repaired into explicit AGENTS and Python-cache rules.

- PR CI follow-up: Windows rejected `fsync` on the read-only descriptor used at final private-file publication. Publication now reopens the completed file in non-truncating read/write mode, preserving bytes and supporting Windows `_commit`; a portable writable-descriptor regression covers the archive/backup boundary. Cross-platform CI is rerun on the fix.
