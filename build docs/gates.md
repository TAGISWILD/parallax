# Parallax gate results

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
| P2 handoff and ops | #4 to #6, #8, #10, #20, #22, #38, #39, #41 | M1 scripted demo; real Codex to Claude Code CLI handoff (2026-12-09, not scored) | Unit matrix green | No | M1 pending |
| P3 qualification | #14 | Windows qualification evidence | Unit matrix green | n/a | Scorecard not frozen |
| P4 cards | #7 | Fixtures | Unit matrix green | No | M2 pending: no B evaluation run |
| P5 distillation | #12, #13, #16 to #18 (worker, contracts v4 and v5, draft materialization). The former `p5/distillation` branch was squash-merged in #13 and has been deleted. | Fixtures | Unit matrix green | No | M2 pending: no ablations or held-out comparison run |
| P6 team sync | #26, #27, #35 to #37, #40 | M3 local run (2026-12-07) and recovery validation (2026-12-08) | S09 access matrix and recovery job green; the full M3 suite (`gate.py M3`) has not run in hosted CI | No: installed apps still run `43f0010` (issue #32) | M3 open: staging restore drill and hosted Stage C pending |

The unit matrix on PR #41 (run 48394886549) needed one rerun of the Windows Python 3.13 job after a 10-second PowerShell timeout in the credentials test; the timeout was raised to 60 seconds afterwards.

| Milestone | Gate | Result | Commit | Date | Recorded by | Evidence link |
|---|---|---|---|---|---|---|
| M0 | Contracts frozen | _pending_ | | | | |
| M1 | Stage 0 scorecard frozen | _pending_ | | | | |
| M1 | Stage A: all `A ·` fixtures; primary metric vs both baselines | _pending_ | | | | |
| M1 | v5 §12 first demonstration recorded | _pending_ | | | | |
| M1b | Stage A2 (optional) | _pending_ | | | | |
| M2 | Stage B: deliberate lookup | _pending_ | | | | |
| M2 | Stage B: automation (benefit, precision, harm, applicability) | _pending_ | | | | |
| M2 | Stage B2: each addition pays for itself; hosted fixtures | _pending_ | | | | |
| M3 | Stage C: access matrix, replay, rebuild, restore, purge targets, 95% within 5 s | Local pass. Hosted CI and staging restore deferred. Gate open. | `1a476ae7ba6b7942f3219c0bd767dfa9d71fff92` | 2026-12-07 | Local acceptance run and staging inspection | [Local M3 evidence](#m3-local-run-on-2026-12-07), [staging backup findings](#m3-staging-backup-inspection-on-2026-12-07), [deferred verification](#m3-closeout-evidence) |

On 2026-12-05, all 34 registered M1 tests passed locally on Windows after integrating upstream revision `8b7057c`. The standard `python tests/benchmarks/parallax/gate.py M1` command covered the scripted demo and offline export. M1 still requires CI on the final commit, a frozen scorecard, the held-out comparison, and a recorded live demo.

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
