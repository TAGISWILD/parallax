# Parallax build plan: overview

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../docs/getting-started.md) and [release status](../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

**Source of truth:** [`design/parallax-design-v5.md`](design/parallax-design-v5.md) (Atharva, 5 Dec 2026).
**This plan:** splits v5 into six phases, two per teammate, so three people (and their coding agents) can build in parallel and merge into one repo without collisions.

If this plan and v5 disagree, v5 wins on *behaviour*; this plan wins on *who builds what, where, and in what order*. Raise a disagreement as a PR to this file.

---

## 1. The six phases

| Phase | Owner | Wave | v5 stage | One-line goal | Doc |
|---|---|---|---|---|---|
| **P1** Local capture core | Aashutosh | 1 | A (capture half) | Store, identity, two adapters, checkpoints and worktree observation, with honest completeness | [P1](phases/P1-local-capture-core.md) |
| **P2** Handoff and local ops | Atharva | 1 | A (handoff half) + A2 | Atomic resume, checkout comparison, descriptive handoff, `parallax` CLI, local ops; optional recoverable artifacts | [P2](phases/P2-handoff-and-local-ops.md) |
| **P3** Qualification and evaluation | Dhruv | 1 | 0 | Pinned adapters with recorded fixtures, natural task mix, baselines, frozen scorecard, release scoring | [P3](phases/P3-qualification-and-evaluation.md) |
| **P4** Decision cards and retrieval | Aashutosh | 2 | B | Private card revisions, evidence and assumptions, applicability, lexical retrieval, attempt budget, safe delivery | [P4](phases/P4-decision-cards-and-retrieval.md) |
| **P5** Distillation and ablations | Dhruv | 2 | B2 | Consent-bound hosted distillation worker, bounded queue, honest dispatch; distillation and vector ablations; B evaluation | [P5](phases/P5-distillation-and-ablations.md) |
| **P6** Team publication and sync | Atharva | 2 | C | Tandem publication service, viewer-specific projections, commit-safe feed, replay, deletion, two-client recovery | [P6](phases/P6-team-publication-and-sync.md) |

**Not in these six phases:** v5 Stage D (automatic team reuse). It is a whole-team effort that starts only after P4, P5 and P6 pass their gates. Section 6 lists what it needs.

**Changes from v5's proposed leads:** v5 gives all of Stage A to Aashutosh and A2 to Atharva with Aashutosh. To give everyone two phases of similar size, Stage A is split: Aashutosh builds capture (P1), Atharva builds handoff (P2) and owns A2 inside P2. Everything else follows v5's leads.

---

## 2. Dependency graph

```mermaid
flowchart LR
  P0["P0: contracts PR<br/>(all three, day 1-2)"]
  P0 --> P1["P1 Local capture core<br/>Aashutosh"]
  P0 --> P2["P2 Handoff + local ops<br/>Atharva"]
  P0 --> P3["P3 Qualification + eval<br/>Dhruv"]
  P3 -- "pinned adapters,<br/>recorded fixtures" --> P1
  P1 -- "real store replaces fake" --> P2
  P1 & P2 & P3 --> M1{{"M1: local handoff gate"}}
  M1 --> P4["P4 Cards + retrieval<br/>Aashutosh"]
  M1 --> P6["P6 Team publication + sync<br/>Atharva"]
  P3 --> P5["P5 Distillation + ablations<br/>Dhruv"]
  P4 -- "card revision API" --> P5
  P4 -- "publishable revisions" --> P6
  P4 & P5 --> M2{{"M2: B / B2 gates"}}
  P6 --> M3{{"M3: C gate"}}
  M2 & M3 --> D["Stage D (team)"]
```

### How parallel work stays unblocked

- **Contracts first.** P0 is a single PR, written together on day 1 to 2, that freezes the shared records, the local SQLite schema and the module interfaces ([01-contracts.md](01-contracts.md)). Every phase codes against those interfaces.
- **Fakes, not waiting.** P2 builds against `InMemoryLedgerStore` (part of P0) until P1's SQLite store lands. P5 builds against the P4 card interface from P0 before P4 finishes. P6 builds its server against the sync contract before P4's cards exist.
- **Fixtures early.** P3's first two slices deliver pinned adapter versions and recorded hook payloads in week 1, so P1 tests against real payloads, not guesses.

---

## 3. Milestones and gates

| Milestone | Contains | Gate (from v5) | Who runs the gate |
|---|---|---|---|
| **M0** contracts frozen | P0 PR merged | All three approve; `parallax.contracts` imports; schema `local_v1.sql` applies to an empty database | All |
| **M1** local handoff | P1, P2, P3 complete | v5 §10 Stage 0 and Stage A gates; all `A ·` fixtures in v5 §11 pass; first demonstration (v5 §12) recorded | Dhruv scores, Atharva demos |
| **M1b** recoverable artifacts (optional) | P2 slices A2 | v5 Stage A2 gate; `A2 ·` fixtures | Atharva |
| **M2** local cards | P4, P5 complete | v5 Stage B and B2 gates; `B ·`, `B/D ·`, `B2 ·` fixtures | Dhruv scores |
| **M3** team sync | P6 complete | v5 Stage C gate; all `C ·` fixtures; at least 95% of online claim updates visible within 5 s under the declared workload | Atharva, with Dhruv on the load test |

A gate is passed when the fixtures are green in CI **and** the gate owner records the result in [`gates.md`](gates.md) with the commit SHA. A failed gate blocks only the work that depends on it.

### Suggested schedule

Adjust to the team's real deadlines. Durations assume part-time student hours.

| Week | Aashutosh | Atharva | Dhruv |
|---|---|---|---|
| 1 | P0 contracts (all) → P1 store + identity | P0 contracts → P2 resume transaction on fake store | P0 contracts → P3 adapter qualification + fixtures |
| 2 | P1 adapters + capture | P2 comparison + renderer + CLI | P3 task mix + baselines + harness |
| 3 | P1 worktree observation + completeness | P2 local ops; swap fake for real store | P3 scorecard freeze; run M1 |
| 4 | P4 cards + evidence + assumptions | P6 server schema + projections + auth | P5 consent + queue + dispatcher |
| 5 | P4 applicability + retrieval + budget | P6 operations + feed + pull/rebuild | P5 distiller + ablations |
| 6 | P4 delivery + fixtures; support M2 | P6 deletion + recovery + client outbox | Run M2 evaluation |
| 7 | Buffer / Stage D prep | P6 fixtures + load test; M3 | Run M3 load test; write-up |
| (opt.) | | P2 A2 artifacts after M1 if time allows | |

---

## 4. Where the code lives

| Repo | What goes there | Language |
|---|---|---|
| `TAGISWILD/parallax` | Standalone `parallax/` client, store, capture, handoff, cards, local distillation, sync client and evaluation harness | Python ≥ 3.10 |
| `tandem-core` | P6 server: publication service, projections, feed, deletion; tables and migrations | TypeScript + Postgres |

Current packaging: Parallax ships independently as `parallaxio` on PyPI, with the `parallax` console script. It is **off by default** behind the compatibility setting `[tool.prism] parallax = true` or `PARALLAX=1`. PRISM is not required. The PRISM integration notes below describe earlier design exploration, not installation prerequisites. Distillation is local-model-only under the later D16 decision; earlier hosted-worker wording is historical.

Package layout, with owning phase:

```
parallax/
  __init__.py            P0
  contracts/             P0 (shared; changes need all three owners)
    records.py           task, attempt, session, checkpoint, observation, handoff, enums
    store.py             LedgerStore protocol + InMemoryLedgerStore fake
    adapters.py          Adapter protocol, CapabilityManifest
    cards.py             card/evidence/anchor/assumption records + CardStore protocol
    jobs.py              hosted job + consent records
    sync.py              operation, receipt, sync state records
    schema/local_v1.sql  local SQLite schema
  store/                 P1  SQLite store, migrations, app-data paths
  capture/               P1  capture policy, event normalisation, completeness, checkpoints
  adapters/              P1  claude_code.py, codex.py, registry.py
  observe/               P1  worktree observation and fingerprints
  handoff/               P2  resume transaction, comparison, renderer, delivery policy
  artifacts/             P2  optional recoverable edit artifacts (A2)
  ops/                   P2  backup, export, recovery, retention, disk-full, diagnostics
  cli.py                 P2  `parallax` command (subcommands added by owners of each feature)
  cards/                 P4  revisions, evidence, applicability, retrieval, budget, delivery log
  distill/               P5  consent, queue, minimiser, dispatcher, transports, providers
  sync/                  P6  outbox, pull, projection cache, access generations
tests/parallax/
  unit/<module>/         owner of the module
  fixtures/adapters/     P3 (recorded hook payloads per pinned version)
  acceptance/            one file per v5 §11 scenario; owner = phase that implements it
tests/benchmarks/parallax/  P3 + P5 evaluation harness (extends existing campaign tooling)
docs/parallax/           this plan; each owner updates their own phase doc
```

---

## 5. Integration points in existing PRISM code

Checked against `prism` at commit `81d2a1b` (22 Oct 2026). Re-check before changing these files.

| Existing file | Why Parallax touches it | Phase |
|---|---|---|
| `prism/hooks/runner.py` | Hook entry: `session_start`, `post_edit`, `session_of`, `host_of`, and the bounded-work helper `_run_bounded`. Parallax capture is called from here, inside the bound, only when enabled. | P1 |
| `prism/hooks/entry.py` | `run_hook` dispatch; add the new hook names (prompt submit, stop, stop failure, compact) if missing | P1 |
| `prism/integrations/claude_code.py`, `codex.py`, `base.py`, `hooks_json.py` | Install the extra hook events Parallax needs, using the existing managed-block and uninstall ledger | P1 |
| `prism/writers/worklog.py` | Existing per-session JSONL worklog in `.aicontext/cache/worklog/`. Parallax does **not** extend it (v5 §9 puts the store outside the checkout); P1 reads it only for migration ideas | P1 |
| `prism/consent/registry.py` | `config_home()` gives a per-user directory; reuse it for the Parallax app-data root | P1 |
| `prism/navigator/decision_memory.py`, `prism/writers/decisions.py` | Existing decisions with a `validity()` check. P4 decides whether cards replace or wrap these | P4 |
| `prism/graph/symbol_table.py`, `prism/incremental/hash_cache.py` | Qualified symbols and content digests for anchors | P4 |
| `prism/cli.py` | Optional `prism resume` alias that forwards to `parallax resume` | P2 |
| `tests/conftest.py` | Blocks all sockets in tests. Parallax tests must pass with the network blocked (recording transports, fake servers) | All |
| `tests/benchmarks/` (`campaign_run.py`, `agent_measure.py`, `costs.py`, `pricing.json`) | Existing agent-campaign tooling; P3 extends it instead of writing a new harness | P3 |
| `pyproject.toml` | Add `parallax` package and `parallax = "parallax.cli:main"` script (P0) | P0 |

---

## 6. After the six phases: Stage D

Starts only when M2 and M3 are recorded as passed. It needs, from v5 §6 and §10:

- automatic team eligibility (audience, approved exact revision, moderation, satisfied required assumptions, no unresolved conflict) enforced on every output path;
- qualified repository, language and environment combinations listed explicitly;
- benefit greater than coordination cost, with harm inside the frozen limits;
- unsupported scopes left as deliberate lookup.

Write `phases/D-automatic-team-reuse.md` when M2 and M3 pass, using the same template.

---

## 7. Decisions to make in P0 (before any phase code)

From v5 §12, "before Stage A". Record each answer in [`decisions.md`](decisions.md).

1. The two adapters for the first release (proposal: Claude Code and Codex, the pair in v5's original handoff demo; P3 confirms they qualify).
2. Supported platforms (proposal: macOS and Linux first; Windows capture best-effort, because PRISM CI already runs on Windows).
3. Capture and privacy policy: the allowlist of captured fields (v5 §5).
4. Attempt lifecycle: what counts as normal resume versus a new attempt (v5 §3).
5. Local schema v1 (the P0 PR itself).
6. Local operational limits: database size, WAL size, retention ages, busy timeout (v5 §9).

---

## 8. Who owns each v5 §11 acceptance fixture

| Scenario (v5 §11) | Phase | Milestone |
|---|---|---|
| A · Delayed hook after takeover | P2 | M1 |
| A · Checkpoint 13 arrives after selection of 12 | P2 | M1 |
| A · Shared-worktree intervening edit | P2 | M1 |
| A · Concurrent editing | P2 | M1 |
| A · Hook dies before writing a gap | P1 | M1 |
| A · Branch rename, moved worktree, staged/untracked-only edits | P1 (P2 renders omissions) | M1 |
| A · Files/index/HEAD change during scan | P1 | M1 |
| A · Unsupported adapter, transcript rotation, stalled worker | P1 | M1 |
| A · Two offline machines resume one task | P2 | M1 |
| A/A2 · Disk full, corruption, migration, old writer | P1 (store) + P2 (ops) | M1 |
| A2 · Artifact with conflicts, symlink escape, binary and exclusions | P2 | M1b |
| B · Unrelated merge, squash, revert, external config drift | P4 | M2 |
| B/D · Required configuration unreadable, changed or expired | P4 | M2 |
| B/D · Three contradictory revisions, later resolution, new arrival | P4 (local); team half in Stage D | M2 |
| B · Restart, normal resume, new session, new revision | P4 | M2 |
| B2 · Withdrawal before dispatch and restart | P5 | M2 |
| B2 · Withdrawal/deletion during an initiated request | P5 | M2 |
| B2 · Queue full, oversized payload, expiry after downtime | P5 | M2 |
| B2/C · Timeout after external/server commit | P5 (provider) + P6 (server) | M2 / M3 |
| C · Operation ID reused with changed payload or expired horizon | P6 | M3 |
| C · Opposite commit order and dependent operations | P6 | M3 |
| C · Snapshot rebuild while new writes/access changes occur | P6 | M3 |
| C · Field-only revocation before cursor catch-up | P6 | M3 |
| C · Revoked membership or unavailable online validation | P6 | M3 |
| C · Private evidence behind a public conclusion | P6 | M3 |
| C · Offline stale edit, deleted source, new job/publication ID | P6 | M3 |
| C · Expired cursor and backup restore | P6 | M3 |
| C · Production roles and tenant boundaries | P6 | M3 |
| A/B · Synthetic release scoring | P3 | M1 / M2 |

P3 turns this table into `tests/parallax/acceptance/registry.toml` (P3 · S07), and CI fails a milestone if any of its scenarios is missing, skipped or `xfail`.
