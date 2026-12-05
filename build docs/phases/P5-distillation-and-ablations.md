# P5 · Distillation and ablations

| | |
|---|---|
| **Owner** | Dhruv |
| **Wave** | 2 (weeks 4 to 6); runs the M2 gate |
| **v5 stage** | B2 (and B evaluation) |
| **Branch prefix** | `p5/` |
| **Status** | Not started |

## Goal

1. An **optional** worker that turns minimised, consented outcome summaries into *draft* cards, with strict bounds on what is sent, when, and for how long, and honest reporting of anything that cannot be guaranteed.
2. Ablations that show whether distillation and vectors each pay for their measured cost.
3. The M2 evaluation of P4 and P5 on held-out tasks.

## Policy conflict to resolve first

PRISM's own principles say it is offline, uses no API keys and never calls a language model (`SECURITY.md`, PR template checklist). Hosted distillation breaks that. Before S04, record a decision (D16 in `decisions.md`) choosing one of:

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

`parallax/distill/`, `parallax/contracts/schema/003_jobs.sql` (via contracts PR), `tests/parallax/unit/distill/`, `tests/benchmarks/parallax/ablations/`.

## Provides / consumes

- **Provides:** consent CLI (`parallax distill consent grant|withdraw|status --provider X`), worker (`parallax distill run`, also started opportunistically, never from inside a hook), draft card revisions with `source=DISTILLED`, ablation reports, M2 gate record.
- **Consumes:** checkpoints and action outcomes (P1), `CardStore` (P4; use a fake from the contract until P4 S01 lands), P3 harness and scorecard.

---

## Slices

### S01 · Consent generations  [ ]

- Contracts PR: `003_jobs.sql` with `consent_generation`, `hosted_job`, `job_loss_marker`, `distill_cursor`, `dispatch_attempt`.
- Per provider: grant creates a new generation with allowed payload classes; withdraw stamps `withdrawn_at`. Re-consent creates a **new** generation; it never revives old jobs (v5 §7).
- Four independent controls (v5 §5): local capture, delivery to an agent/provider, hosted distillation, team publication. This slice only touches hosted distillation.

### S02 · Minimiser  [ ]

- Input: completed-action categories, results and outcome summaries from checkpoints. Excluded: raw prompts, transcript excerpts and transcript pointers.
- Output: UTF-8 payload ≤ 8 KiB per job. Exclusions and secret detection run again here; secret detection is an extra safeguard, not authorisation.

### S03 · Queue admission  [ ]

- Admission and the durable source cursor commit in one transaction.
- Bounds: 8 KiB per job, 1 MiB queued payload per user, 24-hour TTL from capture.
- If admission or minimisation fails and the store is writable: write a payload-free loss marker and advance the cursor atomically. If the store itself fails: write nothing and let completeness become unknown (P1 S09). Never reopen a rotated transcript to rebuild a job.

### S04 · Dispatcher  [ ]

- At dispatch **and** before storing output, check provider, consent generation (not withdrawn), TTL and source deletion generation.
- Withdrawal is coordinated with the start of each outbound request, including retries: a persisted permission is not authorisation to send later.
- Never hold a database transaction across network I/O: read job → commit "dispatching" marker → send → open a new transaction to store output after re-checking generations.
- On startup after downtime, purge expired jobs **before** any dispatch.
- Timeouts without a provider idempotency guarantee are *ambiguous sends*: bounded retries, duplicate cost counted and reported, never "exactly once".

### S05 · Transports  [ ]

- `distill/transport.py` defines the transmission-start boundary. `RecordingTransport` (tests) records the moment a request starts and lets tests inject withdrawal before, during and after.
- Provider transports according to D16. All tests use `RecordingTransport` or a loopback fake; the network stays blocked in CI.

### S06 · Draft card output  [ ]

- Valid responses become **draft** revisions through `CardStore.create/revise` with `source=DISTILLED`: question, proposed conclusion, rejected options, evidence *references*. Never concluded, never approved, never published by the worker.
- Response size limits match request limits; stored derivatives follow the same deletion generations.

### S07 · B2 fixtures  [ ]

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
