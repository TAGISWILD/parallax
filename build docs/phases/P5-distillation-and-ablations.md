# P5 · Distillation and ablations

> Current release policy: D16 selects local-model-only distillation. Earlier hosted-provider or PRISM-extra proposals below are historical and are not supported setup instructions. See the [local distillation boundary](../../docs/local-distillation-boundary.md).

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

| | |
|---|---|
| **Owner** | Dhruv (evaluation); Atharva implementing the local worker |
| **Wave** | 2 (weeks 4 to 6); runs the M2 gate |
| **v5 stage** | B2 (and B evaluation) |
| **Branch prefix** | `p5/` |
| **Status** | Merged: worker, contracts v4 and v5 and draft materialization (#12, #13, #16 to #18). The former `p5/distillation` branch was squash-merged in #13 and has been deleted. S08 is an accounting scaffold. Held-out corpus, scorecard, ablations and M2 are pending. See [gates](../gates.md#where-each-phase-stands-2026-12-10-main-at-d1da86d). |

## Goal

1. An **optional** worker that turns minimised, consented outcome summaries into *draft* cards, with strict bounds on what is sent, when, and for how long, and honest reporting of anything that cannot be guaranteed.
2. Ablations that show whether distillation and vectors each pay for their measured cost.
3. The M2 evaluation of P4 and P5 on held-out tasks.

## D16 decision and transport policy

Atharva selected **(b), local models only**, on 5 December 2026. The standalone package's [local distillation boundary](../../docs/local-distillation-boundary.md) documents it (moved from `SECURITY.md` on 10 December 2026). No hosted transport, keys or fallback is implemented. The original alternatives were:

- (a) ship distillation as a separate optional extra (`prism-ctx[parallax-distill]`), off by default, with per-provider consent, and update `SECURITY.md` to describe it; or
- (b) local models only (loopback, e.g. a local inference server), so PRISM stays "no API keys"; or
- (c) keep distillation out of the shipped package and run it only inside the evaluation harness.

The slices below work for all three; S05's transports change.

## Source of truth in v5

§5 (four independent controls), §7 (all), §8 "Redaction and deletion" (deletion generations fence jobs), §10 Stage B2 row and economics, §11 `B2 ·` and `B2/C ·` fixtures.

## Read before coding

- `docs/parallax/01-contracts.md` §4.2 (jobs) and §4.1 (`CardStore`)
- `parallax/capture/policy.py` (P1) for exclusions; re-apply before egress
- `prism/navigator/semantic.py`, `prism/navigator/bert_numpy.py`, `tests/benchmarks/embedding_bakeoff.py` (existing local embeddings, for the vector ablation)
- `tests/benchmarks/parallax/` (your P3 harness)

## Owned paths

`parallax/distill/`, `parallax/contracts/schema/004_jobs.sql` (via contracts PR), `tests/parallax/unit/distill/`, `tests/benchmarks/parallax/ablations/`.

## Provides / consumes

- **Provides:** consent CLI (`parallax distill consent grant|withdraw|status --provider X`), worker (`parallax distill run`, also started opportunistically, never from inside a hook), draft card revisions with `source=DISTILLED`, ablation reports, M2 gate record.
- **Consumes:** checkpoints and action outcomes (P1), `CardStore` (P4; use a fake from the contract until P4 S01 lands), P3 harness and scorecard.

---

## Slices

### S01 · Consent generations  [x] (local implementation; gates below)

- Contracts PR: `004_jobs.sql` with `consent_generation`, `hosted_job`, `job_loss_marker`, `distill_cursor`, `dispatch_attempt`.
- Per provider: grant creates a new generation with allowed payload classes; withdraw stamps `withdrawn_at`. Re-consent creates a **new** generation; it never revives old jobs (v5 §7).
- Four independent controls (v5 §5): local capture, delivery to an agent/provider, hosted distillation, team publication. This slice only touches hosted distillation.

### S02 · Minimiser  [x] (local implementation; gates below)

- Input: completed-action categories, results and outcome summaries from checkpoints. Excluded: raw prompts, transcript excerpts and transcript pointers.
- Output: UTF-8 payload ≤ 8 KiB per job. Exclusions and secret detection run again here; secret detection is an extra safeguard, not authorisation.

### S03 · Queue admission  [x] (local implementation; gates below)

- Admission and the durable source cursor commit in one transaction.
- Bounds: 8 KiB per job, 1 MiB queued payload per user, 24-hour TTL from capture.
- If admission or minimisation fails and the store is writable: write a payload-free loss marker and advance the cursor atomically. If the store itself fails: write nothing and let completeness become unknown (P1 S09). Never reopen a rotated transcript to rebuild a job.

### S04 · Dispatcher  [x] (local implementation; gates below)

- At dispatch **and** before storing output, check provider, consent generation (not withdrawn), TTL and source deletion generation.
- Withdrawal is coordinated with the start of each outbound request, including retries: a persisted permission is not authorisation to send later.
- Never hold a database transaction across network I/O: read job → commit "dispatching" marker → send → open a new transaction to store output after re-checking generations.
- On startup after downtime, purge expired jobs **before** any dispatch.
- Timeouts without a provider idempotency guarantee are *ambiguous sends*: bounded retries, duplicate cost counted and reported, never "exactly once".

### S05 · Transports  [x] (local implementation; gates below)

- `distill/transport.py` defines the transmission-start boundary. `RecordingTransport` (tests) records the moment a request starts and lets tests inject withdrawal before, during and after.
- Provider transports according to D16. All tests use `RecordingTransport` or a loopback fake; the network stays blocked in CI.

### S06 · Draft card output  [x] (local implementation; v5 contract review pending)

- The worker stages bounded responses without automatically creating cards. Explicit `distill materialize` rechecks the source policy/body/input digest and uses the v5 atomic `CardStore.materialize_distilled` method. It creates a quarantined **draft** with `source=DISTILLED`, a question and proposed conclusion. Rejected options and checkpoint references remain in the linked bounded proposal; no verified evidence or assumptions are invented. Never concluded, approved or published by the worker.
- Response size limits match request limits; stored derivatives follow the same deletion generations.

### S07 · B2 fixtures  [x] (local implementation; gates below)

- `B2 · Withdrawal before dispatch and restart`
- `B2 · Withdrawal/deletion during an initiated request`
- `B2 · Queue full, oversized payload, expiry after downtime`
- `B2/C · Timeout after external/server commit` (provider half; P6 owns the server half)

### S08 · Ablations  [ ]

Using the P3 harness and held-out tasks:

- B without retrieval vs B with lexical retrieval (P4) vs + distilled drafts vs + vectors (PRISM's local embeddings).
- Each addition must pay for its own measured incremental cost (distillation tokens, local compute, review effort) and keep task success (v5 Stage B2).

### S09 · Run M2  [ ]

- Run the B evaluation per the frozen scorecard; apply gates at the adverse interval end; record in `gates.md`. Report harm by severity and exposure, and errors that happened despite an apparently relevant match.

---

## Phase gate (contributes to M2)

- All `B2 ·` fixtures pass with the recording transport.
- D16 recorded; `SECURITY.md` matches the decision.
- Each ablation addition shows net benefit, or is left off by default.

## Out of scope

Concluding or approving cards; team publication; server-side processing.

## Notes for the next slice

<!-- Each PR appends one or two lines here. -->

## Kickoff prompt (first session of P5)

```
Read docs/parallax/AGENTS.md, then docs/parallax/phases/P5-distillation-and-ablations.md,
then docs/parallax/01-contracts.md §4.2. Read v5 §7 completely.

Before any code: summarise the "Policy conflict to resolve first" section and list what
changes in slices S04 and S05 under each of options (a), (b) and (c). Then start slice
P5 · S01: draft the contracts PR content for 003_jobs.sql and show it to me.
Tests never touch the network; use RecordingTransport.
```


## Implementation and remaining gates (5 December 2026)

- Worktree: `parallax-p5-distillation`, branch `p5/distillation`, base merged P2
  `8b7057c`. P5 remains uncommitted; no valuable user store was migrated. The P2
  S05–S10 branch was verified merged with identical tree content and deleted both
  remotely and locally; its clean checkout remains detached.
- **S01 proposal:** contract v4/`004_jobs.sql` because v3/003 already belongs to
  cards. See `../proposals/p5-jobs-v4.md`. Version bump, migration, contract tests
  and contract docs must be a separate contracts PR approved by all three owners.
  Feature work must not bypass that dependency or ship the proposal silently.
- **S02:** projects enums/counts/outcomes/coverage/checkpoint UUIDs only. No raw
  prompt, plan, command, path, transcript content or transcript pointers. Re-applies
  exclusions and secret checks before transport and before output. The deliberately
  narrow payload limits proposal usefulness; no benefit is assumed.
- **S03:** ordered per-provider/session checkpoint cursor and either admission or a
  payload-free loss marker commit together. Storage failure rolls everything back.
  Queued bodies <=1 MiB, individual bodies <=8 KiB, TTL from checkpoint capture,
  not enqueue time. Expired rows purge before startup dispatch. No transcript rebuild.
- **S04/S05:** explicit CLI worker only, outside hooks and behind master/distill
  flags plus exact endpoint/model consent. Inter-process dispatch-boundary lock
  serializes grant/withdraw/source suppression with initiation; response waits hold
  neither that lock nor a SQL transaction. Separate worker lease prevents live job
  stealing. Rechecks current policy, consent/source generations and TTL. Ambiguous
  crash/timeout sends get at most two attempts with duplicate-cost possibility counted.
  Ollama transport uses literal-loopback HTTP, no proxy/redirect/key, no hosted fallback,
  bounded JSON schema, thinking disabled, and unloads the model after the request.
  The operator must trust the local daemon and disable its cloud features; loopback
  and model-name checks alone cannot attest another process's behavior.
- **S06 implemented locally, review pending:** contract v5 and #17 add immutable
  job/card provenance and transactional whole-card logical purge. Explicit
  materialization rechecks current source policy, accepted body and staged input
  digest, then atomically creates one quarantined draft. Repeats return its original
  revision, including after human edits. v4 proposals without digests cannot be
  materialized. Human descendants retain source lifetime/withdrawal/suppression;
  no durable-adoption exemption is implied. Receipts retain budget spending after
  purge. Conflict markers require re-review or dissolve exhausted sets; no private
  P4 API or direct card SQL is used by P5. Contract and feature PRs remain separate.
- **S07:** recording transport fixtures cover withdrawal/source suppression before
  and during initiation, restart, oversized jobs, queue full, expiry after downtime,
  ambiguous retries and worker exclusion. Acceptance tests use another process to
  withdraw consent during an initiated request and crash after initiation before
  response persistence. A real loopback fake proves no transaction spans model wait.
- **S08 partial:** `distill ablation-report` validates complete paired held-out arms,
  training-repository separation, blinded outcome metadata, warm/cold separation,
  measured cost fields and seeded adverse bootstrap intervals. It never enables an
  addition or declares M2. Fixtures are synthetic accounting tests, not experimental
  results. Real P4/PRISM-vector arm runs, workload weights, repo-cluster inference
  and frozen P3 scorecard remain missing. P3 tooling is merged through #14; its consented corpus and scorecard-freeze checklist remain open. No dataset/scorecard/benefit was fabricated.
- **S09 pending:** M2 cannot run until the S06 contract/integration lands, the P3 held-out set and frozen scorecard are ready, and real measured ablations exist. `gates.md` remains pending.
- Independent focused read-only review found no actionable consent/dispatch defects.
  Live synthetic-only smoke: existing `gemma4:e4b`, dedicated temporary Ollama daemon
  with `OLLAMA_NO_CLOUD=1`, one 251-byte validated proposal staged in 6.37s. No model
  download or existing daemon configuration change. An initial unconstrained response
  was rejected; the explicit JSON schema/thinking-disabled repeat passed. This is a
  transport smoke test only, never M2 or evidence of proposal quality.

## Local usage

```
PARALLAX=1 parallax distill identity http://127.0.0.1:11434/api/generate MODEL
PARALLAX=1 parallax distill consent grant --provider EXACT_ID --payload-class results
PARALLAX=1 PARALLAX_DISTILL=1 parallax distill enqueue --provider EXACT_ID --session ID --checkpoint ID
PARALLAX=1 PARALLAX_DISTILL=1 parallax distill run --endpoint http://127.0.0.1:11434/api/generate --model MODEL --local-only-server
PARALLAX=1 parallax distill drafts
PARALLAX=1 PARALLAX_DISTILL=1 parallax distill materialize --job JOB_ID --author NAME
PARALLAX=1 parallax distill consent withdraw --provider EXACT_ID
PARALLAX=1 parallax distill suppress-source --session ID
PARALLAX=1 parallax distill ablation-report observations.json --training-repository TRAINING_REPO
```

Configure the trusted daemon for local-only inference before confirming
`--local-only-server`. Grant does not enable the worker flag. Neither capture nor
handoff approval grants distillation consent. `suppress-source` explicitly covers
P5 only. Review the contract proposal before using these commands on a real store.

- Additional implementation checks: excluded/secret-bearing actions lose associated
  result counts, not only path strings; re-derived immutable source projections
  suppress sends/output after current exclusion changes. TTL uses the oldest
  covered source-action timestamp when available, preventing a delayed checkpoint
  from resetting age. Optional admission/dispatch pauses on low disk/DB capacity
  without falsely advancing source cursors. Regression tests cover each boundary.

- Conservative age rule: outcomes with no traceable covered source-event times are
  refused with `capture_time_unavailable`; importing an old outcome cannot grant
  it a fresh TTL. Empty checkpoints use commit time. The focused follow-up review
  found no source-policy leak or transaction nesting; its optional authorization
  error cleanup was also implemented, with tests proving no send/ambiguous retry
  on a busy authorization read and connection cleanup on any failed authorization.
- Contract review is isolated in [PR #12](https://github.com/TAGISWILD/parallax/pull/12).
  Its contract-only patch passed 107 contract/store tests on a clean main archive
  without P5 feature code. Approval from all three owners is still required.

- Final local checks: **1031 passed, 1 skipped** (optional PRISM parser module absent).
  Latest targeted P5/accounting tests also pass. Ruff check/format and source/test
  mypy pass for darwin, linux and win32 targets. The feature work is published in
  [PR #13](https://github.com/TAGISWILD/parallax/pull/13), stacked on #12. GitHub CI
  runs the Linux/macOS/Windows matrix; inspect its current head checks before merge.
  M2 and scorecard gate results remain pending.

- PR #13 review fixes: opaque P1 path tokens in edit targets or test scopes now
  withhold the complete action, including category/count/result. End-to-end tests
  use `apply_policy` and `build_draft` for excluded and out-of-root dependencies.
  Admission and every worker policy reload resolve the job's registered source
  worktree, never the invocation checkout. Tests invoke both CLI steps from a linked
  worktree and change source exclusions before admission, while queued, at request
  initiation, during response waiting and immediately before final staging. Missing
  or replaced source worktrees and malformed policy files refuse processing.

- Dhruv's #12 schema review is addressed in `36cce0c` and integrated into #13:
  job source session/checkpoint/deletion generation cannot be reassigned by updates,
  and loss-marker reasons accept only the six supported codes. All five added
  regressions failed before the schema change and pass afterward. The isolated
  contract tree passes 955 tests; the integrated P5 tree passes 1013 tests (each
  with one optional PRISM skip). Ruff and source/test mypy pass. Both PRs still
  require owner re-review and successful current-head CI before merging.

- Asu's follow-up review: provider and consent generation now join the immutable
  admission binding in #12; provider swaps and rebinding to a later consent
  generation are rejected, while unchanged assignments/lifecycle updates work.
  Source policy no longer validates and then reopens TOML: each selected user/project
  file is parsed once, with flags and exclusions built from that validated snapshot.
  Real-file mutation regressions cover both settings locations, with environment
  flags enabled and with flags coming from the file itself. The next check rejects
  the malformed file. Contract validation: 957 passed, one optional skip. Integrated
  validation: 1019 passed, one optional skip; Ruff and source/test mypy pass, including
  Linux/Windows typing targets. Owner re-review and current-head CI remain required.

- Dhruv's latest #13 findings are fixed: file edits with no usable target are
  withheld (tested through a narrowed P1 capture allowlist and checkpoint builder).
  Failure finalization changes only a still-dispatching job, preserving withdrawal
  or source-suppression discard while finishing its receipt. Returned model-payload
  byte counts are recorded before validation, including malformed, oversized,
  foreign-evidence and secret-bearing output. All nine regression cases failed
  before the changes and pass afterward, including timeout/discard combinations.
  Full validation: 1024 passed, one optional skip; Ruff and source/test mypy pass
  for macOS/Linux/Windows targets. #12's approved contract is unchanged.

- Follow-up #13 scope/retry review: command outcomes without a verifiable test
  scope are withheld, including real P1 captures where `test_scope` was removed
  and compound commands conceal the test program. Explicit scoped commands remain
  eligible. A definitive HTTP 404 is terminal after one attempt, with no possible
  duplicate counted, even if its error body is interrupted. Interrupted requests
  and ambiguous server failures retain bounded retries. Receipts count observed
  HTTP body bytes, including envelopes and error/invalid output, without retaining
  bodies. Regression coverage includes actual loopback 200/404/500 responses and
  interrupted error bodies. Full validation: 1031 passed, one optional skip; Ruff
  and source/test mypy pass for macOS/Linux/Windows targets. #12 is unchanged.

- S06 follow-up: proposed contract #17 is based on merged main `5c61421`.
  Its isolated tree passes 1078 tests with one optional PRISM skip and all static
  checks. The stacked feature adds source-worktree CLI acceptance, two-process
  duplicate/withdraw/suppress races, partial-write rollback, stale metadata/read
  guards and content-free delivery notices with unchanged spending. Independent
  static review found no actionable feature defect; regression tests also cover
  exact conflict choices after source purge. GitHub Actions currently refuses to
  start jobs because of account billing/spending limits; this is not a test result.

- S06 integrated validation: **1098 passed, one optional PRISM skip**; all **34 M1
  gate tests pass**. Ruff check/format and source/test mypy pass, including Linux
  and Windows typing targets. Hosted CI is unverified because jobs are refused
  before startup by GitHub account billing/spending limits. No automatic reuse
  or publication was enabled, and neither v5 PR has been merged.

- Review follow-up: original capture timestamps/deadlines are immutable; final
  delivery and conflict-resolution writes fence live source authority against
  their canonical receipt timestamps. Tokenization-time expiry/withdrawal/source
  suppression produces no entry and no new charge. Conflict scopes are redacted
  before lazy purge, expired-member resolution refuses, and CLI re-resolution
  remains effective after refresh. Body-free delivery references preserve migrated
  card identity and full revision UUIDs. The deadline is shown before materializing
  and editing/concluding a derived card. Independent scratch-copy review reproduced
  all 27 focused cases and added withdrawal/suppression immediately before receipt
  insertion, with no output or charge. No actionable issue was found in that check.
  Follow-up validation: **1111 passed, one optional skip**, **34 M1 gate tests
  pass**; isolated contract validation **1084 passed, one optional skip**. Ruff
  check/format and source/test mypy pass for macOS/Linux/Windows typing targets.
  Hosted CI remains blocked at startup by account billing/spending limits.

- Asu review follow-up: the origin trigger rejects timestamps at or after the
  immutable job deadline. Materialization samples the clock again after its card,
  index and quarantine writes; expiry at that boundary rolls all of them back.
  Redacted conflict matching requires every surviving card to remain concluded
  on the same current question. Moving one survivor to another question creates
  a separate conflict rather than absorbing it into the old redacted set.
  Equality/late-expiry rollback and changed-question regressions reproduce the
  original failures and pass after these fixes; same-scope refresh stays covered.
  Validation after these fixes: **1116 passed, one optional skip**; **34 M1
  gate tests pass**; isolated contract suite **1086 passed, one optional skip**.
  Ruff check/format and source/test mypy pass, including Linux/Windows typing
  targets. Hosted jobs still refuse startup because of account billing limits.
