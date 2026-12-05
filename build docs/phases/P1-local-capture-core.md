# P1 · Local capture core

| | |
|---|---|
| **Owner** | Aashutosh |
| **Wave** | 1 (weeks 1 to 3) |
| **v5 stage** | A, capture half |
| **Branch prefix** | `p1/` |
| **Status** | Not started |

## Goal

Every qualified adapter session that runs against a selected task leaves an honest, durable local record: who ran, in which worktree, what was requested, what actions completed, what the worktree looked like, and how complete that record is. Nothing here renders a handoff (P2 does that); P1 makes sure there is something true to render.

## Source of truth in v5

§1 (scope), §2 (adapter qualification, hooks bounded), §3 (identity; task, session, checkpoint, worktree observation records), §4 "Capture completeness" and "Worktree isolation and observation", §5 (capture policy), §9 (local storage).

## Read before coding

- `docs/parallax/01-contracts.md` (all of §1 to §3 and §5)
- `prism/hooks/runner.py` (`session_start`, `post_edit`, `session_of`, `host_of`, `_run_bounded`), `prism/hooks/entry.py`
- `prism/integrations/base.py`, `claude_code.py`, `codex.py`, `hooks_json.py` (how hooks are installed and uninstalled)
- `prism/consent/registry.py` (`config_home()`, `repo_key`)
- `prism/writers/worklog.py` (existing per-session JSONL; Parallax does not extend it)
- P3's manifests and fixtures under `tests/parallax/fixtures/adapters/` once S01 of P3 lands

## Owned paths

`parallax/store/`, `parallax/capture/`, `parallax/adapters/`, `parallax/observe/`, Parallax-guarded changes in `prism/hooks/` and `prism/integrations/`, and `tests/parallax/unit/{store,capture,adapters,observe}/`.

## Provides / consumes

- **Provides:** `SqliteLedgerStore` (passes the shared contract suite), `observe.observe_worktree(worktree, policy, budget_ms) -> WorktreeObservation`, `adapters.registry.get(name)`, `capture.ingest_hook(hook_name, payload)`, migrations runner.
- **Consumes:** contracts (P0); capability manifests and fixtures (P3 S01 to S02).

---

## Slices

Tick each slice in the PR that completes it.

### S01 · App-data directory, connection and migrations  [ ]

- Store root: `<config_home()>/parallax/` (override `PARALLAX_HOME`), created with owner-only permissions (0700 on POSIX; on Windows, inherit the user profile ACL and note it). Refuse to open a store on a path that looks like a network or cloud-sync folder (Dropbox, OneDrive, iCloud Drive, SMB/NFS mounts); report why (v5 §9).
- `store/connect.py`: open SQLite with `journal_mode=WAL`, `foreign_keys=ON`, `synchronous=NORMAL`, `busy_timeout` from D6 (short in hooks, longer in CLI).
- `store/migrate.py`: applies `local_v1.sql` and later numbered files under an exclusive migration lock (a lock file plus `BEGIN EXCLUSIVE`). Records `contract_version` and `store_id` in `schema_meta`.
- A client whose code version is older than the store's `contract_version` refuses to write and says how to upgrade (v5 §9 "Refuse incompatible old writers").
- **Tests:** fresh store; re-open; migration lock contention; old-writer refusal; cloud-folder refusal.
- **Done when:** `SqliteLedgerStore` can be constructed in tests via a temp `PARALLAX_HOME`.

### S02 · SqliteLedgerStore: identity and reads  [ ]

- Implement `register_repo`, `register_worktree`, `start_task`, `append_request`, `new_attempt`, `open_session`, and all read methods from 01-contracts §3.1.
- Add the SQLite factory to `tests/parallax/contract/test_store_contract.py`.
- **Done when:** identity and read parts of the contract suite pass for both stores.

### S03 · SqliteLedgerStore: capture, checkpoints and takeover  [ ]

- `ingest`: dedupe by source id or offset (unique partial indexes); assign `local_seq`; update `session_capture_state`.
- `commit_checkpoint` and `take_over` both run in `BEGIN IMMEDIATE` transactions, so they serialise (v5 §4 resume step 2). `take_over` checks membership, tip and generation, inserts the handoff, bumps `holder_generation`, sets `holder_session_id` and `current_checkpoint_id`. On any mismatch it rolls back and returns the current state.
- Checkpoints from a non-holder session are stored but never move `current_checkpoint_id`.
- Keep write transactions short; no I/O other than SQLite inside them.
- **Tests:** full contract suite, plus a two-process race test (`multiprocessing`) where two `take_over` calls with identical expectations run concurrently: exactly one wins.
- **Done when:** the whole contract suite passes for SQLite.

### S04 · Repository and worktree identity  [ ]

- `parallax repo register` (CLI command lives in P2's CLI; the function lives here: `capture.identity.register(path)`).
- Repo identity: write a random repo ID into `<git-common-dir>/parallax-repo-id` on explicit registration. Linked worktrees share the common dir, so they map to one repo. A matching remote URL alone never joins a repo (v5 §3).
- Worktree identity: write a worktree ID into the per-worktree git dir (`git rev-parse --git-dir`) as `parallax-worktree-id`. `git worktree move` and branch renames keep it, so identity is stable (v5 §11 "Branch rename, moved worktree").
- `last_seen_path`, branch and HEAD are refreshed as observations on every session start.
- `shared_mode` is set only explicitly (`register_worktree(..., shared_mode=True)`), never inferred.
- **Tests:** linked worktree maps to same repo; moved worktree keeps ID; renamed branch keeps ID; separate clone with same remote gets a different repo ID.

### S05 · Capture policy and normalisation  [ ]

- `capture/policy.py`: load `CapturePolicy` from config (D3 defaults), apply the field allowlist, exclusion globs (before persistence), command minimisation (`program` = first token, `command_digest` = SHA-256 of the full command; the full command is never stored by default).
- Path handling: root-relative; normalise according to the actual filesystem (probe case sensitivity once per worktree and cache it); never lowercase globally (v5 §4).
- Excluded paths become `path_token` only when `hide_excluded_paths` is on.
- **Tests:** table-driven cases for allowlist, exclusion, `.env` variants, secrets in command arguments, case-insensitive filesystems (simulated).

### S06 · Claude Code adapter  [ ]

- `adapters/claude_code.py` implementing the `Adapter` protocol for the version(s) P3 pins, using P3's recorded fixtures as the only source of truth for payload shapes.
- Map hook events to `EventKind`. Use the adapter's own session ID as `adapter_session_ref`. Use an event ID or durable offset only if the manifest says one exists; otherwise both are `None` and coverage cannot be `CONTIGUOUS`.
- Rate-limit or error termination maps to `TURN_FAILED` with `rate_limited=True` only when the payload says so.
- Plan capture: if the manifest shows a to-do or plan tool payload, capture it as `PLAN_UPDATED` with its source and time.
- Installation: extend `prism/integrations/claude_code.py` to register the extra hook events Parallax needs, inside PRISM's managed config and uninstall ledger, only when Parallax is enabled.
- **Tests:** replay every fixture through `normalise`; unknown event types produce no events and no crash; unqualified version → manifest `None` → MCP/CLI fallback only.

### S07 · Codex adapter  [ ]

- Same as S06 for Codex, including project hook trust requirements as recorded in the manifest. Where the manifest has no rate-limit signal, rely on S09's inactivity rule and do not invent one.

### S08 · Hook wiring  [ ]

- In `prism/hooks/runner.py`, after PRISM's own work and only when Parallax capture is enabled, call `parallax.capture.ingest_hook(hook_name, payload)` inside `_run_bounded` with a Parallax-specific budget (D6).
- `ingest_hook` resolves the worktree, finds the **selected** task for that worktree (explicit selection, v5 §1; set by `parallax task start/select`), opens or reuses the session, normalises and stores events. No selected task → nothing captured; `parallax status` says so.
- Any exception is caught, logged locally without payload text, and leaves the agent unaffected.
- **Tests:** hook latency budget respected under a slow disk simulation; disabled flag does not import `parallax`; exception path returns normally.

### S09 · Completeness  [ ]

- Coverage per session (v5 §4): `CONTIGUOUS` only with ids or offsets and no detected discontinuity; `KNOWN_LOSS` only when a gap record proves loss; otherwise `UNKNOWN`.
- Discontinuity detection from ids/offsets; duplicates tolerated without ids.
- If the store is writable but a hook payload fails admission, write a payload-free gap and advance the cursor atomically. If the store itself fails, write nothing and let coverage become `UNKNOWN` on the next successful write (v5 §4, §7).
- Optional bounded spool (off by default) follows the same privacy and quota rules.
- Expose `last_event_at` and `last_checkpoint_at`; P2 renders them with the adapter's capability limits.
- **Tests:** hook dies before writing a gap → `UNKNOWN`, never "complete"; replayed duplicate with ids → `duplicate`; offset jump → gap with `KNOWN_LOSS`.

### S10 · Worktree observation  [ ]

- `observe/worktree.py` using git plumbing only: `git rev-parse HEAD`, `git ls-files -s -z` (index fingerprint = SHA-256 of output), `git status --porcelain=v2 -z --untracked-files=all`, and content digests for changed and untracked files (working fingerprint).
- Staged, unstaged and untracked are separate `Area`s. Index and working fingerprints are independent (v5 §4).
- Stability: read HEAD and index fingerprint before and after; if either changed, retry within `scan_budget_ms`; if still changing, mark `UNSTABLE`, or `PARTIAL` if the budget ran out mid-scan. Never present a sequence of reads as an atomic snapshot.
- Entry statuses: excluded, unreadable, missing, oversized (over `max_entry_bytes`), unstable, unsupported (submodules, special files). Do not follow symlinks outside the root; record them as unsupported.
- **Tests:** temp repos for each status; a background thread that edits during the scan; symlink escape; submodule; binary and large files; case-insensitive simulation.

### S11 · Checkpoint builder  [ ]

- Commit a checkpoint on `TURN_STOPPED`, `TURN_FAILED`, `COMPACTING`, `SESSION_ENDED`, and after a `COMMAND_FINISHED` that ran tests. Rate-limit checkpoints to at most one per N seconds per session (D6) except on failure or end events.
- Contents: source range, request revision in force, latest plan snapshot with its source and age, completed action outcomes since the previous checkpoint, coverage, and an observation reference.
- Observation inside a hook must fit the hook budget. If it does not, commit the checkpoint with `observation_id=None` and queue a bounded background observation that attaches by creating a *new* checkpoint (checkpoints are immutable).
- Test results stay attached to the observation and command that produced them (v5 §4).
- **Tests:** checkpoint sequence is gapless; immutability trigger fires; failed, interrupted and not-run tests stay distinct.

### S12 · Acceptance fixtures owned by P1  [ ]

Write these in `tests/parallax/acceptance/` (names from v5 §11):

- `A · Hook dies before writing a gap`
- `A · Branch rename, moved worktree, staged/untracked-only edits` (capture side)
- `A · Files/index/HEAD change during scan`
- `A · Unsupported adapter, transcript rotation, stalled worker` (capture side: declared fallback; unknowns stay unknown; no server needed)
- `A/A2 · Disk full, corruption, migration, old writer` (store side: optional ingestion stops; incompatible writes rejected)

---

## Phase gate (contributes to M1)

- Shared contract suite passes for SQLite, including the two-process race.
- All P1-owned `A ·` fixtures pass on macOS and Linux CI.
- Hook overhead with Parallax enabled stays within the D6 budget at p95 when replaying P3 fixtures.
- With Parallax disabled, PRISM's full test suite and hook timings are unchanged.

## Out of scope

Rendering, resume, CLI commands (P2); cards (P4); any network; distillation; Antigravity and Grok Build adapters (later, after M1).

## Notes for the next slice

<!-- Each PR appends one or two lines here: surprises, decisions, follow-ups. -->

## Kickoff prompt (first session of P1)

```
Read docs/parallax/AGENTS.md, then docs/parallax/phases/P1-local-capture-core.md,
then docs/parallax/01-contracts.md. Skim the v5 sections listed under "Source of truth".
Then read prism/hooks/runner.py, prism/hooks/entry.py and prism/integrations/base.py.

We are on slice P1 · S01 in this worktree. Restate the slice's goal, the files you will
create or change, and its done-when criteria. Then implement it with tests. Keep Parallax
inert when disabled. Run ruff, mypy and pytest tests/parallax before each commit.
When done, tick S01 in the phase doc and add a line under "Notes for the next slice".
```
