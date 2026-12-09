# Parallax gate results

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../docs/getting-started.md) and [release status](../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

A gate passes only when its fixtures are green in CI and the result is recorded here with the commit SHA. See 00-overview §3.

## Where each phase stands (2026-12-10, `main` at `d1da86d`)

Status words used in this repository, from weakest to strongest. A later word does not imply an earlier one was skipped, and none implies a gate has passed.

| Word | Means |
|---|---|
| **Implemented** | The code exists and its own tests pass. |
| **Merged** | It is on `main`. |
| **Tested locally** | The relevant suite or acceptance script ran on a developer machine; the run is recorded here or in the PR. |
| **Hosted CI green** | The GitHub Actions job passed on a commit of `main` or a PR into it. |
| **Deployed** | The installed apps and stores use it. |
| **Gate passed** | The row for it in the table below says so, with a commit SHA. |

| Phase | Merged to `main` | Tested locally | Hosted CI | Deployed | Gate |
|---|---|---|---|---|---|
| P0 contracts | #1, #3 | Contract suite | Unit matrix green on PRs through #41 | No | M0 pending: owner approvals are not recorded |
| P1 capture | #2, #19, #21 | M1 scripted demo, 34 tests (2026-12-05) | Unit matrix green | No | M1 pending |
| P2 handoff and ops | #4 to #6, #8, #10, #20, #22, #38, #39, #41 | M1 scripted demo; real Codex to Claude Code CLI handoff (2026-12-09, not scored); instrumented real-task run and negative, ownership, stale-checkpoint and privacy cases ([evidence](#evidence-for-issue-33-run-on-2026-12-09), not scored) | Unit matrix green | No | M1 pending |
| P3 qualification | #14 | Windows qualification evidence; three-task synthetic pilot of the Stage A arms (not the gate) | Unit matrix green | n/a | Scorecard not frozen; no consented task inventory |
| P4 cards | #7 | Fixtures | Unit matrix green | No | M2 pending: no B evaluation run |
| P5 distillation | #12, #13, #16 to #18 (worker, contracts v4 and v5, draft materialization). The former `p5/distillation` branch was squash-merged in #13 and has been deleted. | Fixtures | Unit matrix green | No | M2 pending: no ablations or held-out comparison run |
| P6 team sync | #26, #27, #35 to #37, #40 | M3 local run (2026-12-07) and recovery validation (2026-12-08) | S09 access matrix and recovery job green; the full M3 suite (`gate.py M3`) has not run in hosted CI | Local P6 upgrade to `fc5aaf5` recorded in #35; remaining live Codex/Claude verification is open in #32 | M3 open: staging restore drill and hosted Stage C pending |

The unit matrix on PR #41 (run 48394886549) needed one rerun of the Windows Python 3.13 job after a 10-second PowerShell timeout in the credentials test; the timeout was raised to 60 seconds afterwards.

| Milestone | Gate | Result | Commit | Date | Recorded by | Evidence link |
|---|---|---|---|---|---|---|
| M0 | Contracts frozen | Open. `parallax.contracts` imports and `local_v1.sql` applies to an empty database (verified). The all-three-owners approval is not recorded. | `ae72107f45ce4a87010755a75a92d406ba61d0e6` | 2026-12-09 | Issue #33 evidence run | [M0 check](#m0-contracts-frozen) |
| M1 | Stage 0 scorecard frozen | Open. Candidate `p3-pilot-v1` is unmerged by owners and untagged. Nothing frozen. | | | | [Freeze checklist](../docs/evidence/scorecard-freeze-checklist.md) |
| M1 | Stage A: all `A ·` fixtures; primary metric vs both baselines | Open. `A ·` fixtures: 34 tests pass locally. The held-out comparison against both baselines has not been run. A synthetic nine-attempt pilot exists and is not the gate. | `346ba106e5821f76091bf8d7cbae3d089b1548cb` (pilot harness) | 2026-12-09 | Issue #33 evidence run | [Pilot](../docs/evidence/m1-baseline-pilot.md) |
| M1 | v5 §12 first demonstration recorded | Open. One real Codex to Claude Code task handoff was recorded, with negative, ownership, stale-checkpoint and privacy cases. The §12 scenario itself (staged edit, untracked file, failed test, shared-worktree second adapter, forced scan limit, capture failure) was not run with real apps. Owner review of the demonstration is not recorded. | `346ba106e5821f76091bf8d7cbae3d089b1548cb` | 2026-12-09 | Issue #33 evidence run | [Real-task demonstration](../docs/evidence/m1-real-task-demo.md) |
| M1b | Stage A2 (optional) | _pending_ | | | | |
| M2 | Stage B: deliberate lookup | Open. No B evaluation run. | | | | [M2 status](#m2-cards-and-distillation) |
| M2 | Stage B: automation (benefit, precision, harm, applicability) | Open. No held-out comparison. | | | | [M2 status](#m2-cards-and-distillation) |
| M2 | Stage B2: each addition pays for itself; hosted fixtures | Open. No ablations run. `gate.py M2` does not pass: four registered B2 test files are missing. | `ae72107f45ce4a87010755a75a92d406ba61d0e6` | 2026-12-09 | Issue #33 evidence run | [M2 status](#m2-cards-and-distillation) |
| M3 | Stage C: access matrix, replay, rebuild, restore, purge targets, 95% within 5 s | Local pass. Hosted CI and staging restore deferred. Gate open. | `1a476ae7ba6b7942f3219c0bd767dfa9d71fff92` | 2026-12-07 | Local acceptance run and staging inspection | [Local M3 evidence](#m3-local-run-on-2026-12-07), [staging backup findings](#m3-staging-backup-inspection-on-2026-12-07), [deferred verification](#m3-closeout-evidence) |

On 2026-12-05, all 34 registered M1 tests passed locally on Windows after integrating upstream revision `8b7057c`. The standard `python tests/benchmarks/parallax/gate.py M1` command covered the scripted demo and offline export. M1 still requires CI on the final commit, a frozen scorecard, the held-out comparison, and a recorded live demo.

## Evidence for issue #33 (run on 2026-12-09)

Run for [issue #33](https://github.com/TAGISWILD/parallax/issues/33) on one Windows 11 machine. Product code: `ae72107f45ce4a87010755a75a92d406ba61d0e6` (`main`). Harness and tests: `346ba106e5821f76091bf8d7cbae3d089b1548cb`, clean working tree. No gate changed state; this section records what was run and what is still missing. Nothing below is a hosted CI result.

| Evidence | Where |
|---|---|
| One real task handed from Codex CLI 0.162.1 to Claude Code 2.1.337, plus a fresh read-back conversation | [m1-real-task-demo.md](../docs/evidence/m1-real-task-demo.md) |
| Eleven deterministic negative, ownership, stale-checkpoint and privacy cases (also in the test suite) | [m1-real-task-demo.md](../docs/evidence/m1-real-task-demo.md#deterministic-cases-no-model), [records](../docs/evidence/m1-protocol-checks.json) |
| Three-task, nine-attempt synthetic pilot of the three Stage A arms | [m1-baseline-pilot.md](../docs/evidence/m1-baseline-pilot.md) |
| Scorecard freeze and held-out inventory decision sheet | [scorecard-freeze-checklist.md](../docs/evidence/scorecard-freeze-checklist.md) |

Neither installed app version is a pinned adapter version (decision D1 pins Claude Code 2.1.247 and Codex 0.141.0), and Parallax labels the resulting handoff `unqualified_adapter`.

### Checks run for this evidence

Python 3.14.4 on Windows 11, in a virtual environment installed with `pip install -e ".[dev]"` from the pull request's worktree (`python -I -c "import parallax"` resolved inside it). These historical checks cover source and tests at `fbfe9c0`; subsequent review fixes also change the harness and are checked separately.

| Check | Result |
|---|---|
| `ruff check parallax tests` | Clean |
| `ruff format --check parallax tests` | 213 files already formatted |
| `mypy` | No issues in 112 source files |
| `mypy --explicit-package-bases tests` | No issues in 92 source files |
| `pytest -q -p no:cacheprovider` (full suite) | Exit status 0, no failures or errors, 28 skips by progress count (the project's `-q` option hides pytest's summary line, so counts are approximate); 8 min 44 s |
| `python tests/benchmarks/parallax/gate.py M1` | 34 passed in 26.5 s |
| `tests/benchmarks/parallax/test_real_task_demo.py` | Passed in the full suite |

The later review fixed POSIX consent permissions, isolated MCP transcript lookup and app-hook defaults, and added nonzero live-demo failure statuses with regression tests. The recorded live/pilot measurements were not rerun. Their original isolation limitations are documented in [the evidence record](../docs/evidence/m1-real-task-demo.md#how-to-reproduce); they do not certify the corrected harness or close a gate.

### M0: contracts frozen

| Requirement (00-overview §3) | Result |
|---|---|
| `parallax.contracts` imports | Verified on `ae72107` with `python -I -c "import parallax.contracts"`. |
| `local_v1.sql` applies to an empty database | Verified: it executed on an empty in-memory SQLite database and created 14 tables. The store has since migrated well past v1 (the P6 recovery validation below opens stores at v12); the requirement as stated is about v1 only. |
| All three owners approve | **Not recorded.** The P0 pull request (#1) was merged by its author with no review or comment on it. No `parallax-m0` tag exists on the remote, although 02-git-workflow.md lists one for M0. Later contract pull requests show partial approvals: #3 records reviews from one owner (Aashutosh), while #12 and #17 record approvals from two (Aashutosh and Dhruv) and only comments from Atharva. If the owners approved elsewhere (for example in chat), it is not recorded in the repository. |

M0 stays open until the three approvals are recorded here and the tag is placed.

### M1: local handoff

**Done locally.** All 34 registered M1 tests pass (`python tests/benchmarks/parallax/gate.py M1`; see the checks above for this run). One real app-to-app handoff completed: agent A (Codex) saved an understanding with a failed approach, a rejected approach and three uncertainties and stopped; a code commit landed; agent B (Claude Code) previewed, accepted using the preview's own selection token, found `code_moved` and verified the changed code, found one handed-over claim out of date, finished the task (test failing before, passing after) and saved its own understanding; a fresh third conversation read the result back. Declined or absent approval gave no takeover and no content, wrong and stale IDs were refused, the holder generation incremented and the old holder's late save was refused, excluded paths were withheld and `valid_cursor` was not.

**Still open, precisely:**

1. Scorecard not frozen and not tagged; owners must decide the margins and workload ([checklist](../docs/evidence/scorecard-freeze-checklist.md)).
2. No consented held-out task inventory (at least 12 tasks on 3 repositories, split by whole family and repository). The only tasks run so far are synthetic.
3. Stage A held-out comparison against `prompt_diff` and `human_handoff` not run; therefore the primary metric (seconds to first correct action) has no measured result.
4. The demonstration was one MCP-based handoff on a tiny task. The v5 §12 scenario was not run with real apps, and no reviewer other than the harness has recorded that the demonstration meets M1.
5. Adapter pins versus installed versions: the evaluated builds are unqualified (see above); owners must re-pin or re-qualify.
6. Hosted CI on the final commit is out of scope of this run.
7. Possible defect found in the pilot, not root-caused: a successor's own session log may be linked as an absent predecessor's log, which then keeps moving the selection and can make `parallax_continue_accept` refuse ([details](../docs/evidence/m1-baseline-pilot.md#what-went-wrong)). Seen only with a stand-in predecessor.

### M2: cards and distillation

Not evaluated. The P4 and P5 held-out comparisons and ablations have not been run, so nothing here supports a claim that distillation or automation improves outcomes. The decision D16 limits distillation to local models with no hosted transport. `python tests/benchmarks/parallax/gate.py M2` exits 1 on `ae72107`: the registry lists `test_b2_withdrawal_before_dispatch_and_restart.py`, `test_b2_withdrawal_deletion_during_an_initiated_request.py`, `test_b2_queue_full_oversized_payload_expiry_after_downtime.py` and `test_b2_c_timeout_after_external_server_commit_provider.py`, and none of these files exists. Whether the scenarios are covered under other names, or were retired by the local-model-only decision, was not investigated; the registry and the tests must agree before the gate can be run. Open: the Stage B and B2 evaluations, the P4 and P5 scorecard inputs, and the fixture registry fix.

### M3: team sync

Unchanged. Local results above ([2026-12-07 run](#m3-local-run-on-2026-12-07), [2026-12-08 recovery validation](#p6-recovery-validation-on-2026-12-08)) are preserved and are not a substitute for the deferred items. Without the Tandem fixtures, `gate.py M3` on `ae72107` collects 10 items: 1 passes and 9 are skipped, and the gate fails because skips are not allowed. Not done here and still required: hosted Stage C CI on the final commit and the isolated staging restore drill with the evidence listed under [M3 closeout evidence](#m3-closeout-evidence). The staging backup inspection of 2026-12-07 found no archived WAL and no backup tooling; nothing has changed that finding. Hosted CI was not examined in this run.

## M3 local run on 2026-12-07

The table identifies the Parallax application revision under test. S10 adds the gate fixtures and record below. The run used the supplied Tandem source tree with S01–S07 applied, PostgreSQL 16.16, and Linux containers on Docker Desktop for Windows with 22 logical CPUs visible to Docker. The Node acceptance files matched the supplied source. The Tandem archive has no Git commit metadata. Its 246-file SHA-256 fingerprint is `cfce102bc0ba3f643871d9d3e04a45c8396e813ff96f7dddcfc3b17437d4d754`, computed over sorted lines of `<file SHA-256>  <relative POSIX path>` with LF terminators.

### Stage C fixtures

`python tests/benchmarks/parallax/gate.py M3` exited successfully in 179.36 seconds. All ten registered scenarios were covered by **9 passing test items**, with zero skips or expected failures. The run included Tandem's HTTP replay, database concurrency, MCP revocation, advisory wake and recovery suites, plus Parallax's two-client role matrix, snapshot rebuild, CLI and scheduled purge checks. The separate sync unit run passed all eight tests.

### D10 deletion and retention

| Target | Local evidence |
|---|---|
| Suppression at commit | Revision withdrawal, publication deletion and source deletion suppressed the affected projections before purge. A stale operation targeting a new publication ID was rejected against its retired source. |
| Managed active-store purge within 24 hours | The release orchestrator running as `tandem_orch` cleared the seeded active publication payloads in **43.210 seconds** from the start of the delete request. The test observed the scheduled worker without calling purge itself. The deletion suite also verified transitive derivative removal and queued conflict cleanup. Search and export used the authorized projection. |
| Persisted team cache expires after 24 hours | The accelerated-clock test swept old projections on the next pull and preserved the outbox. The live CLI test hid team data when online validation failed. |
| Seven-day retry window and 30-day feed | The live tests replayed a valid ticket once, rejected an expired ticket, checked a fresh receipt's expiry and retained a 29-day feed row. The maintenance fixture removed expired receipts and tickets and pruned 31-day feed history. |
| Deletion and revocation records retained for at least 90 days | Maintenance kept recent markers and removed fixture markers aged to 91 days. Permanent retired identities remained. |
| Recoverable backups for seven days | The isolated restore passed locally. The deployed staging recovery window remains unverified. |

### Claim visibility

Two event gateways and one web process served four online observers across two active sessions in one workspace and repository. The workload alternated 40 claim updates at 1.98 updates per second. Timing ran from the start of each HTTP write through the observer's wake and HTTP read of the new generation. All **160 of 160 observations** arrived within five seconds, against a target of at least 95%. **p95 was 512 ms** and the slowest observation was **524 ms**.

### Local recovery

The Tandem restore drill covered a **1.552-second backup gap** and took **811 ms** through verification, including an initial attempt with the authority unavailable. The target stayed held until it reconciled the authoritative deletions and access revocations. The CLI fixture verified fresh login and rebuild, preserved a private draft and pending writes, and rejected the old token and cursor.

## M3 staging backup inspection on 2026-12-07

Chauhan's read-only inspection at **12:27 UTC** found Tandem staging running PostgreSQL **16.12** in Docker on `storm`. D12 specifies Neon as the recovery provider. The deployed PostgreSQL instance had `archive_mode = off`, with `archive_command` and `archive_library` unset. The archive statistics showed no archived WAL since the last reset.

The inspection found no pgBackRest, WAL-G, or Barman executable on the host PATH or inside the PostgreSQL container. The inspected timers and Chauhan and root crontabs showed no Tandem backup schedule. These checks found no evidence of external backups or snapshots. Settings, permissions, and staging data were untouched. The operator did not start a restore.

**Verdict:** The seven-day recoverable window and the 15-minute recovery point target remain unverified. Continuous WAL archiving is absent from the inspected PostgreSQL configuration. Before the isolated drill, confirm the staging recovery mechanism with Chauhan and identify a usable base backup or snapshot and the recovery points it supports. For point-in-time recovery, establish the required WAL coverage through the selected recovery point.

### M3 closeout evidence

P6 implementation is complete on `p6`. The hosted Stage C CI run and the isolated staging restore drill are deferred. The seven-day recovery window and staging recovery targets remain unverified. M3 remains open pending the evidence below.

| Requirement | Evidence to record |
|---|---|
| Seven-day staging recovery window | Confirm which backup provider protects the deployed Tandem database. Record the oldest and newest usable recovery points in UTC and the backup chain covering the interval, including WAL continuity for point-in-time recovery. The deployed PostgreSQL instance differs from the Neon deployment specified in D12. If staging will use a different provider, record that decision before relying on its drill. |
| At most 15 minutes of ordinary publication data loss | With Chauhan, restore to an isolated instance. Record the simulated incident cutoff and the timestamp of the last recovered acknowledged ordinary publication write. Use known writes around the chosen recovery point to verify the measured gap. |
| Reopening within two hours | Record the simulated incident start and when the isolated instance passes reopening checks, including authorization and a fresh client rebuild. Keep the restored instance isolated from staging traffic. |
| Zero lost acknowledged deletions or access revocations | Compare acknowledged security changes through the cutoff with the post-reconciliation results. Verify deleted payloads remain suppressed, revoked readers are denied, pre-restore credentials and cursors are rejected, and a fresh client rebuild preserves private drafts. Keep serving paths closed if the authoritative security changes cannot be verified. |
| Green hosted Stage C suite | Run `python tests/benchmarks/parallax/gate.py M3` with the dependencies and fixtures listed in S10 of the [P6 plan](phases/P6-team-publication-and-sync.md). Record both source revisions and the hosted result, including any skips. |

## P6 recovery validation on 2026-12-08

Independent check of the migration and outbox recovery fixes merged in PR #27 ([issue #29](https://github.com/TAGISWILD/parallax/issues/29)). It does not change the M3 gate, which remains open.

**Revisions.** Parallax merge `fc5aaf548bf3bd3cc830f36dde1f730892dc32ee`; the two fixes found here are `59ecab0` and `9a37754`, and the live recovery test is `09c2af2`. Tandem base `80474ecbc5e6e8800deded2e766d31dbe412653c` (the pin proposed in PR #34) with the S01–S07 patches from the Parallax merge applied. Host: Windows 11, Docker 29.7.2.

### Checks

| Check | Revision | Result |
|---|---|---|
| Full test suite, Python 3.12.14, six workers | `fc5aaf5` | 1386 passed, 26 skipped |
| Full test suite, Python 3.12.14, six workers | `09c2af2` | 1392 passed, 27 skipped |
| Sync, store, contract and migration-lineage tests, Python 3.10.8 | `09c2af2` | 182 passed, 7 skipped |
| Ruff check and format, mypy on package and tests | both | Clean |
| `scripts/parallax-s09.sh` (access matrix and recovery test) | `09c2af2` | 2 passed, no skips |
| `gate.py M1` | `09c2af2` | 34 passed |

**Skips.** The full suite skips the S09 matrix and the new recovery test without the compose stack (both ran through the script above), and POSIX, symlink and mount checks on Windows. `test_c_sync_cli.py`, `test_c_sync_rebuild.py` and the six `test_c_tandem_m3.py` scenarios were **not run**: their S05, S08 and M3 fixtures were not set up. Hosted CI, Linux and macOS hosts, and a host-side Python 3.13 run were also not covered.

### Migrations

Each store was written by the code of the historical revision itself, then opened by the merged build.

| History | Writer | Result at v12 |
|---|---|---|
| `main` v9 | `43f0010` | Store ID and all rows kept, including cards, a working note, an understanding revision and transcript entries |
| Original P6 v5 | `296a6ea` | Store ID, private records, projection cache and outbox row kept. The row was inserted directly because no outbox writer existed yet |
| Original P6 v6 | `420cd1e` | Same |
| Original P6 v7 | `13767b1` | Same, with both pending intents; the queued registration and submission replayed once, in order |

A P6 v5 store opened by a `main` client becomes a mixed v8 or v9 store, because those clients accepted it. The merged build refused it without writing, but with `table sync_state already exists`. `9a37754` reports it as an incompatible mixed history. No conversion exists for such a store.

### Outbox recovery

Run with the merged `Outbox` against the patched Tandem, reading server rows back.

| Scenario | Result |
|---|---|
| Response lost after commit | The identical envelope replayed; one revision |
| Ticket expired before delivery | Review, then new tickets after confirmation; one revision |
| Ticket expired after commit | Review, then reconciled from server state with no write |
| Stale version | Conflict; a retry needs confirmation at the current version |
| Replacement credential, same publisher | Delivered once or reconciled; the owned old envelope retired |
| Another publisher, same local store | The author's envelopes kept; the other's writes went to review or were refused |
| Registration shared by two pending revisions | Kept in either replay order; the later writer must confirm the current version |
| Denied operation | Moved to review; an independent write applied |
| `--expected-version` on a card never published | **Defect:** stayed pending and blocked every later write in the session. Fixed in `59ecab0` |

Publishing, including each recovery attempt, asks for confirmation, and declining changes nothing. `sync pull` replays envelopes already confirmed without asking again.

### Not covered: local quarantine

Queued publication replay bypassing local quarantine is tracked separately in [issue #28](https://github.com/TAGISWILD/parallax/issues/28). It was not evaluated or changed here, and nothing above shows that replay respects quarantine.
