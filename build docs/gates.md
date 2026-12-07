# Parallax gate results

A gate passes only when its fixtures are green in CI and the result is recorded here with the commit SHA. See 00-overview §3.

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
