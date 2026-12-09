# Parallax local handoff demo (P2 S05–S10)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../docs/getting-started.md) and [release status](../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

Author: Atharva. These commands run locally without a server or model. The automated
fixture demo uses provisional synthetic Claude Code and Codex hook payloads; a live
recording with Dhruv and P3's qualification/evaluation is still required for M1.

## Setup and explicit session binding

Install `parallaxio` in a Python 3.10+ environment. Set `PARALLAX=1`. The default is
inert, including hook paths. Keep app data on a private local filesystem, outside
checkouts, network shares and cloud-synced folders. `PARALLAX_HOME` overrides its
location. Place `--cwd PATH` **before** the command when working from elsewhere.

```sh
parallax repo register --shared-worktree
parallax task start 'Fix login redirect'
parallax task status
```

Normal capture binds the host's real session identity. For manual/offline use,
`parallax task session --adapter codex --adapter-version 0.162.0 --ref ACTUAL_HOST_SESSION`
returns the session ID. This only binds capture; it does not take over an existing
holder. Do not invent a host identity to simulate automatic capture. `task amend`
adds a request; `task replace` records a replacement. Neither starts an attempt;
`task retry` explicitly starts one. Ambiguous follow-ups use `task amend --ambiguous`.

## Shared checkout demonstration

1. In adapter 1, stage an edit to `src/app.py`, leave `scratch.py` untracked, run a
   failing test, and capture a checkpoint. Keep its task/checkpoint IDs.
2. Select an unrelated task in adapter 2. Edit and restage `src/app.py` in the same
   checkout, then capture its checkpoint. The two task histories remain separate;
   files and the index are shared.
3. Inspect `parallax handoff show --task TASK_A --json`. The JSON has schema version
   1. It includes the selected checkpoint, original failed test and its recorded
   observation, other activity, capture limitations and a newly scanned comparison.
4. Bind the actual successor session to TASK_A using `task session --task TASK_A`.
   `parallax resume --task TASK_A --session SUCCESSOR` prints a **filtered** preview
   and asks once. Default approval carries only a notice. To approve individual
   fields for this invocation, repeat `--allow-field`, e.g. `--allow-field tests`.
   `--yes` skips the interactive confirmation, not policy or atomic checks.
5. Preview and confirmation prompts go to stderr; stdout contains only the final
   approved block after takeover commits. Private approval is rechecked after an
   interactive confirmation; changed approval requires a new invocation.
6. An intervening checkpoint/generation change fails takeover with exit 4. Select
   again explicitly; there is no automatic retry. A selection-metadata failure
   after a committed task creation/takeover exits 3 and explains how to repair it.

`handoff show` is explicit private local inspection, not an automatically approved
provider payload. For persistent delivery approval, create owner-only
`PARALLAX_HOME/delivery.toml` outside the repository:

```toml
[[approvals]]
adapter = "codex"
adapter_version = "0.162.0"
provider = "local"
point = "cli"
fields = ["goal", "requests", "plan", "tests", "capture", "comparison", "labels"]
```

### Working notes (D19, opt-in)

With `PARALLAX_NOTES=1` (or `parallax_notes = true` under `[tool.prism]`), the agent's
final message of each turn, which the pinned hosts send in `Stop` and `StopFailure`,
is kept as a redacted working note. Any agent or person can also leave one on purpose:
`parallax note add "what I tried, what failed, what to do next"`, or the MCP tool
`parallax_handoff_note` (`parallax card serve-mcp`). `parallax note list` shows them.
Notes reach the next agent only when `notes` is approved for that destination, e.g.
`parallax resume --session ID --allow-field notes`, or `"notes"` in `delivery.toml`.

Approval matches all four destination fields exactly. Use `--provider` to identify
the intended consumer; the CLI makes no provider network call. Repository config
cannot grant approval. Exclusions still remove whole blocks, including associated
digests. Receipts record **prepared**, not received. Interactive preview and its approval
recheck each create a prepared receipt; receipt counts are not delivery counts.
Failed logging emits no block.

Staged P1 entries currently contain `git:` object IDs. S02's qualified content
comparison accepts SHA-256 digests, so staged rows stay `UNKNOWN` while a changed
index fingerprint can be `CHANGED`. Sparse inventories, omissions and legacy/import
ownership also remain uncertain. No comparison claims who edited a shared file or
that a failed test now passes. Generations do not fence filesystem writes.

## Isolated worktrees

```sh
parallax worktree new parallel --from HEAD
parallax --cwd ../REPO-parallel task start 'Independent work'
```

The new worktree is registered in isolated mode and has its own files/index. No task
is silently selected there. Git checkout hooks are suppressed during creation. Repository checkout filters
(such as LFS) can still run under local Git configuration.
Names must be short slugs and existing destinations are refused. Use different test
databases, ports and other external resources for concurrent agents. A Git worktree
that succeeds before registration fails is preserved for manual registration.

Use `parallax resume` directly. An earlier PRISM-side forwarding bridge was an
experiment, not a prerequisite or a supported installation step for this release.
Parallax does not invoke PRISM during setup or require it for continuation.

## Local operations and manual recovery

```sh
parallax backup /PRIVATE/PATH/ledger-backup.sqlite3
parallax task export TASK_ID > task.pxl
parallax task import task.pxl
parallax handoff pin --task TASK_ID --checkpoint CHECKPOINT_ID
parallax retention                 # preview only, 30-day proposal default
parallax retention --apply
parallax doctor --share
```

Backups use SQLite's online API (including committed WAL data), an integrity check,
a deadline and atomic no-replace publication. They contain the **core ledger**, not
Git files, delivery approvals/receipts, pin metadata or import archive sidecars.
Keep backups private. An export is a bounded, filtered descriptive snapshot, not an
edit artifact: it contains request/checkpoint descriptions, not source files or raw
events. Its checksum detects accidental damage and is not authentication.

Import reapplies current exclusions, creates a new active task plus a closed
unverified source-lineage stub, and leaves it unselected. Source IDs are provenance,
never local authority. Imported ownership and capture completeness are unknown;
foreign test observation IDs are retained only as namespaced descriptive provenance.
No files are restored and no source holder is revoked. Historical descriptions are
kept in a private `.pxl` sidecar, with only the selected summary materialized as an
uncertain checkpoint. Two offline machines can resume their own new lineages.

Retention processes at most 10,000 eligible events per explicit run. Only old events
on closed tasks with no checkpoints are removed, with an atomic loss marker and
coverage downgrade. Every checkpoint, handoff and checkpointed session is protected,
including pinned ones. Required history is never silently deleted to hit the size
cap. Pruning optional event rows also removes their deduplication keys; P1 capture
refuses closed tasks, but direct ledger ingestion could accept an old source ID
again. The loss marker and uncertainty remain. There is no implicit VACUUM: deleting rows may not shrink the database file.
Large stores/receipts/archives may require deliberate backup and archival by the
owner. D6's numeric limits remain proposals pending agreement. P1 handles ingestion
`SQLITE_FULL`; P2's optional-maintenance guard stops optional work on low free space.
Explicit operations always report failure. Hook latency is not persisted by P1;
doctor reports it as unavailable rather than inventing a statistic.

On corruption: stop writing, retain the damaged store and sidecars, run read-only
`doctor --share`, and resume manually in a **new** store from a verified online
backup or explicit task archive. Never copy just a live WAL database file. A backup
only recovers its recorded snapshot; later/lost history is not reconstructed. For a
full-ledger restore, close all clients and put the verified backup under the configured
DB filename (`ledger.db`) in a new private local store root. Do not combine old
WAL/SHM files with it. Validate doctor output before opening writers. Archive imports
are safer when a new independent task lineage is desired.

## Automated reproduction

```sh
python -m pytest -o addopts='' tests/parallax/acceptance/test_v5_s12_demo.py
python -m pytest -o addopts='' tests/parallax/acceptance/test_a_p2_handoff_boundaries.py
```

The first suite exercises both actual adapter normalizers, staged/untracked state,
an original failure, unrelated shared-checkout restaging, a fresh comparison,
explicit takeover, separate worktrees, a forced entry-size scan limit and a durable
capture-failure gap. S09 also exercises delayed late checkpoints, selection 12/13,
independent offline imports, plus the P1 storage-safety acceptance suite and P2 ops
unit/CLI tests for disk full, corruption, version refusal, backups and retention.
All ordinary tests block outbound network access. This is local fixture evidence;
Windows/Linux runtime CI and the live M1 evaluation are separate requirements.

Recoverable edit artifacts (S11–S13, A2/M1b) remain gated until M1 is recorded.
