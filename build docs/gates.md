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
| M3 | Stage C: access matrix, replay, rebuild, restore, purge targets, 95% within 5 s | Local pass / hosted pending | `1a476ae7ba6b7942f3219c0bd767dfa9d71fff92` | 2026-12-07 | Local acceptance run | [Local M3 evidence](#m3-local-run-on-2026-12-07) |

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
| Recoverable backups for seven days | The isolated restore passed locally. Hosted Neon retention remains pending. |

### Claim visibility

Two event gateways and one web process served four online observers across two active sessions in one workspace and repository. The workload alternated 40 claim updates at 1.98 updates per second. Timing ran from the start of each HTTP write through the observer's wake and HTTP read of the new generation. All **160 of 160 observations** arrived within five seconds, against a target of at least 95%. **p95 was 512 ms** and the slowest observation was **524 ms**.

### Local recovery

The Tandem restore drill covered a **1.552-second backup gap** and took **811 ms** through verification, including an initial attempt with the authority unavailable. The target stayed held until it reconciled the authoritative deletions and access revocations. The CLI fixture verified fresh login and rebuild, preserved a private draft and pending writes, and rejected the old token and cursor.

### Hosted evidence still required

The formal M3 verdict remains pending until the registered fixtures run green in CI and the staging drill verifies the deployed seven-day Neon recovery window, the 15-minute recovery point and two-hour reopening targets, and zero lost acknowledged deletions or revocations. The local drill uses disposable PostgreSQL database clones. It exercises replay and holds but cannot establish the hosted backup configuration, deployed worker delivery, or ingress latency.
