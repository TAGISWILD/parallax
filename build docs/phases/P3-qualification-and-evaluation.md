# P3 · Qualification and evaluation

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

| | |
|---|---|
| **Owner** | Dhruv (with component owners for adapter details) |
| **Wave** | 1 (weeks 1 to 3); runs the M1 gate |
| **v5 stage** | 0 |
| **Branch prefix** | `p3/` |
| **Status** | Windows qualification evidence and evaluation tooling available. A three-task synthetic pilot of the Stage A arms ran on 2026-12-09 ([evidence](../../docs/evidence/m1-baseline-pilot.md)); it is not the gate. Consented task intake, owner scorecard freeze ([checklist](../../docs/evidence/scorecard-freeze-checklist.md)) and the M1 evaluation are pending. |

## Goal

Make everything else measurable and honest before tuning starts:

1. Pin two adapter versions and record what each one *actually* does (no assumed hook capability is a release dependency, v5 §2).
2. Give P1 sanitised recorded payloads to build against.
3. Build the evaluation harness, the natural task mix, the held-out split, both baselines and a frozen scorecard, so M1 and M2 are scored against numbers fixed in advance.
4. Own the acceptance-fixture registry that tells CI which v5 §11 scenarios each gate needs.

P3's first two slices unblock P1, so they come first, in week 1.

## Source of truth in v5

§2 "Adapter qualification", §10 "Economics and evaluation", §10 Stage 0 row, §11 (all fixtures, as registry owner), §12 (first demonstration, with P2).

## Read before coding

- `docs/parallax/01-contracts.md` §3.2 (`CapabilityManifest`)
- `tests/benchmarks/`: `campaign_run.py`, `campaign_tasks.json`, `agent_measure.py`, `agent_score.py`, `agent_stats.py`, `costs.py`, `pricing.json`, `multihost.py`, `edit_bench.py` (existing agent-campaign tooling; extend it rather than starting over)
- `docs/benchmarks.md` (how PRISM measured itself before)
- `tests/conftest.py` (network blocking; recordings must replay offline)

## Owned paths

`tests/parallax/fixtures/`, `tests/parallax/acceptance/conftest.py`, `tests/parallax/acceptance/registry.toml`, `tests/benchmarks/parallax/`, `.github/workflows/` (coordinated), `docs/parallax/gates.md` entries for M1 and M2.

## Provides / consumes

- **Provides:** `manifest.toml` + fixtures per pinned adapter version; `tests/benchmarks/parallax/recorder.py`; replay helper `fixtures.replay(adapter, version, scenario)`; harness entry point `python tests/benchmarks/parallax/run.py`; `scorecard.toml`; fixture registry and CI gate check.
- **Consumes:** P1 adapters (to replay), P2 CLI and renderer (to run arms), P4 retrieval and P5 distillation (for M2).

---

## Slices

### S01 · Adapter qualification: Claude Code and Codex  [x] (Windows evidence)

- Pick and pin one version of each (record exact version strings in `decisions.md` D1).
- `tests/benchmarks/parallax/recorder.py`: a tiny hook command that appends its stdin, hook name, time and process exit context to a JSONL file. Install it for every hook event the adapter documents, in a scratch repo.
- Run scripted sessions that exercise: session start, prompt, tool use, file edit, plan or to-do update, test command, normal stop, compaction, session end, user interrupt, killed process, and a real or simulated rate limit. Record what fires, in what order, with which identifiers.
- Write `tests/parallax/fixtures/adapters/<adapter>/<version>/manifest.toml` matching `CapabilityManifest`. Anything not demonstrated is `unknown`. Note context-delivery points and payload limits only as observed or documented for that exact version.
- **Done when:** both manifests and raw recordings exist (raw recordings stay on your machine until S02 sanitises them).

### S02 · Sanitiser and replay  [x]

- `tests/benchmarks/parallax/sanitize.py`: replaces prompt text, file contents, home paths, usernames, tokens and URLs with stable placeholders, keeps structure, ordering and identifiers. Fails if a known secret pattern survives.
- Commit sanitised fixtures under `tests/parallax/fixtures/adapters/<adapter>/<version>/*.jsonl`, one file per scenario.
- `tests/parallax/fixtures/replay.py`: feeds a fixture through `prism.hooks` entry points (or directly into `Adapter.normalise`), with a fake clock.
- Re-qualification procedure (v5 §2): a new adapter version gets new recordings and a manifest **before** its capture or delivery path is enabled. Document it in `tests/parallax/fixtures/adapters/README.md`.
- **Done when:** P1 S06 and S07 can be built purely from these fixtures.

### S03 · Natural task mix and held-out split  [ ]

- With teammates' consent, list real recent tasks from their own repos (prism, tandem-core, and one more), described by family (bug fix, refactor, feature, test repair, config), repository, size and whether a switch or overlap occurred naturally.
- Choose 12 pilot tasks × 3 repeats (v5 says this is a pilot, not a release-sized sample). Split by task family and repository **before** any tuning; keep a held-out set that nobody tunes on.
- Store task definitions (prompt, starting commit, verification command, expected outcome notes) in `tests/benchmarks/parallax/tasks/`.

### S04 · Baselines  [x]

- For A: (1) original prompt plus `git diff`; (2) a structured handoff template filled by hand from the same information a careful developer would write.
- For B (used in M2): (1) the same setup without retrieval; (2) ordinary repository documentation.
- Each baseline is a harness arm with a written procedure, so it is not quietly weakened.

### S05 · Harness  [x]

Extend the existing campaign tooling in `tests/benchmarks/parallax/`:

- Arms, paired commits, varied arm order, separated warm and cold cache runs.
- Counts: billed and cached input, output, distillation tokens, manual correction time, publication/review effort, local compute, wall time, turns, time and tokens to first correct action.
- Failures and timeouts scored at common limits and kept in denominators.
- Blinded outcome review: outcomes exported without arm labels to a review sheet; labels joined after scoring.
- Harmful reuse logging: exposed decision, incorrect action or corrective work, severity, event count, exposed attempts, exposure rate (v5 §10).

### S06 · Scorecard freeze  [ ]

`tests/benchmarks/parallax/scorecard.toml`, merged and tagged **before** any tuning on held-out data:

- A's primary metric (time **or** tokens to first correct action; pick one), numeric secondary regression margins and verification-loss margins.
- B's gates from v5: ≥ 20% net token reduction on overlapping tasks, < 10% overhead on unrelated tasks, ≥ 70% relevance precision, positive workload-weighted overall savings.
- Harm limits by severity; rule that a critical security disclosure or destructive harmful-reuse event blocks the pilot.
- Minimum exposure, supported workloads, operational budgets (hook latency p95, store growth).
- Interval method: predeclared 95% intervals that respect task families and repeated runs (for example a cluster bootstrap over families); gates apply to the adverse end, including an upper harm bound when zero events are observed.
- `test_synthetic_release_scoring.py`: the `A/B · Synthetic release scoring` fixture, including v5's worked example (10% overlap, 20% saving on overlap, 9% overhead elsewhere → 6.1% overall loss → must fail).

### S07 · Acceptance fixture registry and CI gate check  [x]

- `tests/parallax/acceptance/registry.toml`: every v5 §11 scenario → owning phase → test file → milestone.
- A pytest plugin or CI step that fails a milestone job when a required scenario has no test, is skipped or is `xfail`.
- CI jobs: `parallax-unit` (every PR), `parallax-acceptance-m1` / `-m2` / `-m3` (run on PRs touching those phases and nightly).
- M1 is active in CI. Enable each later job when its required suite is present. The registry and command retain strict checks for every milestone.

### S08 · Run M1  [ ]

- Run v5 §12 with Atharva (P2 S10). Run the A evaluation on the held-out set against both baselines. Record results, commit SHA and the scorecard version in `gates.md`. If an interval crosses a boundary, collect more held-out evidence instead of calling it.

---

## Phase gate (contributes to M1)

- Both adapters have manifests and sanitised fixtures; every declared adapter path is demonstrated (v5 Stage 0).
- Scorecard, supported platforms and versions, operational limits and failure rubric frozen before tuning.
- Registry covers every v5 §11 scenario.

## Out of scope

Building product features; tuning retrieval (P4) or distillation (P5).

## Notes for the next slice

<!-- Each PR appends one or two lines here. -->

Exact-version Windows JSONL recordings now cover two installed hosts. The older single-event JSON examples remain provisional. See the [qualification evidence](../../tests/parallax/fixtures/adapters/README.md) and [pilot procedure](../../tests/benchmarks/parallax/README.md). The runnable statistical scorer and milestone registry are in place. Real task consent, independent review, scorecard merge/tag, and the integrated P2 demo remain outstanding. Keep S08 pending until the application fixtures and both held-out comparisons pass.

## Kickoff prompt (first session of P3)

```
Read docs/parallax/AGENTS.md, then docs/parallax/phases/P3-qualification-and-evaluation.md,
then docs/parallax/01-contracts.md §3.2. Read v5 §2 "Adapter qualification".

We are on slice P3 · S01. Build tests/benchmarks/parallax/recorder.py: a hook command
that appends its stdin plus hook name and timestamp as one JSON line to a file given by
PARALLAX_RECORD_FILE, never fails, never touches the network, and finishes fast. Add
tests. Then write a short checklist (in this phase doc's notes) of the scripted
scenarios I should run for each adapter. Do not invent adapter behaviour: anything we
have not recorded stays "unknown" in the manifest.
```
