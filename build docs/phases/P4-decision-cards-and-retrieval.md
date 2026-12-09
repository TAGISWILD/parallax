# P4 · Decision cards and retrieval

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../docs/getting-started.md) and [release status](../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

| | |
|---|---|
| **Owner** | Aashutosh (Dhruv evaluates) |
| **Wave** | 2 (weeks 4 to 6); starts after M1 |
| **v5 stage** | B |
| **Branch prefix** | `p4/` |
| **Status** | Merged (S01 to S11 in #7). Automatic delivery remains gated on Dhruv's B evaluation, which has not been run. |

## Goal

Let a developer or agent record a decision as a **private card** with scoped evidence and required assumptions, find it later by deliberate lookup, and, only where measured benefit and applicability checks allow, have a short entry delivered automatically within a strict per-attempt budget.

Deliberate lookup can ship on its own. Automatic delivery ships only if every B gate passes (v5 §10).

## Source of truth in v5

§3 (card/evidence, anchor/assumption records; revisions), §5 (untrusted rendering, publication preview fields), §6 (all), §10 Stage B row and economics, §11 `B ·` and `B/D ·` fixtures.

## Read before coding

- `docs/parallax/01-contracts.md` §4.1 (cards) and §6 (interfaces)
- `prism/navigator/decision_memory.py` (`validity`, `search_decisions`) and `prism/writers/decisions.py`: PRISM already stores decisions with a validity check. S04 decides how cards relate to them.
- `prism/graph/symbol_table.py`, `prism/incremental/hash_cache.py` (qualified symbols and digests for anchors)
- `prism/navigator/textcorpus.py`, `prism/navigator/fusion.py` (existing lexical retrieval you may reuse)
- `parallax/handoff/delivery.py` (P2; cards are delivered through the same path)

## Owned paths

`parallax/cards/`, `parallax/contracts/schema/002_cards.sql` (via a contracts PR), `tests/parallax/unit/cards/`, card MCP tools registered in `prism/mcp/server.py` (small, flag-guarded change).

## Provides / consumes

- **Provides:** `SqliteCardStore` (implements `CardStore`), `cards.applicability.check(revision, observation) -> ApplicabilityReport`, `cards.retrieve.lookup(query, deliberate=True)`, `cards.retrieve.automatic(context, attempt) -> list[DeliveredEntry]`, `cards.publish.preview(revision, audience) -> PublicationPreview` (for P6), CLI `parallax card ...`, MCP `parallax_card_lookup`.
- **Consumes:** `LedgerStore` (attempt identity), `observe.observe_worktree` (P1), `handoff.delivery` (P2), PRISM symbol table and digests, P3 scorecard.

---

## Slices

### S01 · Card schema and store  [x]

- Contracts PR first: `002_cards.sql` with `card`, `card_revision` (immutable, `revision_no`, `supersedes`), `evidence`, `assumption`, `anchor`, `card_delivery`, `attempt_budget`, and an FTS5 table over question, conclusion and claim text. Immutability triggers like the checkpoint table.
- `SqliteCardStore`: `create`, `revise` with `expected_revision_no` (conflict → error that preserves the submitted proposal), `revision`, `latest`.
- Any change to conclusion, evidence, assumptions or material context creates a new revision; approval and applicability never carry over automatically (v5 §3).

### S02 · Evidence, anchors and assumptions  [x]

- Evidence names the claim it supports, the source revision or dirty-state digest, procedure or review, result, issuer, environment and required assumptions (v5 §6). Example to test: a cross-replica Redis claim backed only by a single-process login test is **insufficient**; it must record a two-replica procedure and target configuration.
- Anchors from PRISM: root-relative path, qualified symbol (from `symbol_table`), parser version, digest, role, verification method, observation, expiry.
- Unclassified assumptions default to `REQUIRED`.

### S03 · Applicability checker  [x]

- For each assumption and anchor, verify with its method against a current observation: `symbol_digest`, `file_digest`, `config_key` (value at a key in a config file), `manual` (always `UNKNOWN` for automation).
- Result per revision: `CHECKED` (all required assumptions verified), `CHANGED`, or `UNKNOWN`. Missing, changed, unreadable, ambiguous or expired required assumptions block every automatic path (v5 §6). Informational gaps are shown as limitations.
- A file-level check counts only if it actually establishes the required assumption.
- A merge is a delivery observation, not proof. Squash merges need destination mapping and renewed checks; a revert removes automatic eligibility for affected revisions.
- **Tests:** `B · Unrelated merge, squash, revert, external config drift` (unchanged symbols do not approve a conclusion).

### S04 · Relationship to PRISM decision memory  [x]

- Read `decision_memory.py` and `writers/decisions.py`. Choose one and record it in `decisions.md`: (a) cards wrap existing decisions as imported revisions with `UNKNOWN` applicability, or (b) existing decisions stay as they are and cards are separate, with a one-way import command.
- Do not change PRISM decision behaviour when Parallax is disabled.

### S05 · Explicit authoring and deliberate lookup  [x]

- CLI: `parallax card new`, `revise`, `conclude`, `withdraw`, `show`, `list`, `lookup "QUERY"`.
- MCP tool `parallax_card_lookup(query, anchors?)`: deliberate, separately measured, obeys the delivery policy; returns entries with origin and limitations.
- Agents may *propose* a card (draft) through MCP; only a human or explicit CLI action concludes it.

### S06 · Retrieval  [x]

- Candidates: anchor overlap with the current context (paths and symbols from PRISM's packet for the prompt) plus lexical match (FTS5 BM25), with a discount for broadly touched utilities (anchor document frequency).
- **Filter eligibility before ranking** (v5 §6): editorial state concluded, current applicability `CHECKED`, no unresolved conflict for the scope, not quarantined, not withdrawn. Unknown dependency scope → deliberate lookup only.
- No embeddings in this phase; vectors are a P5 ablation.

### S07 · Attempt budget and delivery log  [x]

- Automatic delivery: at most 3 short entries and an initial cumulative 1,000-token automatic card budget **per attempt** (tuning defaults). Count entries, automatic expansions, retries and evidence text. Handoff and code budgets are reserved separately.
- Budget state lives in `attempt_budget`; it survives restarts and normal resume; a new revision does not reset it; only an explicit new attempt starts a new budget, and that is recorded (v5 §6, D4).
- Delivery log by revision and destination; no repeats; a reserved control budget for correction or withdrawal notices after prior delivery.
- Token estimates use the destination tokenizer where available, otherwise a conservative bound.
- **Tests:** `B · Restart, normal resume, new session, new revision`.

### S08 · Rendering and delivery paths  [x] (own frame until P2's handoff.delivery lands)

- Render entries through `handoff.delivery` with the untrusted-data framing, origin, evidence summary and limitations (v5 §5). No instruction priority, no tool permissions.
- Delivery points: prompt-time and mid-session only where the adapter manifest says delivery is supported; otherwise deliberate lookup.
- Feature flag `parallax_cards` (default off) controls automatic delivery separately from deliberate lookup.

### S09 · Local conflicts  [x]

- Contradictory concluded revisions on the same scope form a conflict set. Affected automatic reuse is suppressed until a human resolves the exact revisions and scope; a newly arriving contradictory revision reopens it. Proposals are never discarded (v5 §3, §6).
- **Tests:** `B/D · Three contradictory revisions, later resolution, new arrival` (local half; the team half belongs to Stage D).

### S10 · Publication preview for P6  [x]

- `cards.publish.preview(revision, audience)`: shows exactly which fields, metadata and evidence links would be visible. A public field must not expose a private attachment, anchor, title or conflict description through a reference (v5 §5).

### S11 · Acceptance fixtures owned by P4  [x]

- `B · Unrelated merge, squash, revert, external config drift`
- `B/D · Required configuration unreadable, changed or expired` (zero automatic entries on prompt and mid-session paths; deliberate lookup explains why)
- `B/D · Three contradictory revisions, later resolution, new arrival` (local)
- `B · Restart, normal resume, new session, new revision`

---

## Phase gate (contributes to M2)

- Deliberate lookup: all P4 fixtures pass; can ship behind `parallax` alone.
- Automatic delivery: Dhruv's B evaluation meets every scorecard gate (benefit, precision, harm, applicability) on held-out tasks, at the adverse end of the interval.

## Out of scope

Hosted distillation and vectors (P5); team publication (P6); automatic team reuse (Stage D).

## Notes for the next slice

<!-- Each PR appends one or two lines here. -->

- **Order and numbering (D18):** the cards schema is `003_cards.sql`, contract v3, stacked on Atharva's PR #3 (v2). This branch also implements v2 in `SqliteLedgerStore` (P1 work PR #3 needed), so merge #3 first, then this.
- **S01/S02:** `SqliteCardStore(ledger)` shares the ledger database and write lock (`write_transaction()` / `read_connection()` on the ledger). `create(repo_id, ...)` per the v3 contract. Only explicit or human revisions can conclude; distilled (P5) and agent proposals stay drafts. Evidence sufficiency is `cards.evidence.assess(evidence, requires={"replicas": ">=2", ...})` over `key=value` environment facets.
- **Anchors:** file digests, symbol digests (Python via `ast`; other languages through PRISM's parsers when `prism-ctx` is installed, otherwise `unsupported`), config keys in JSON/TOML/INI, and manual. Line endings are normalised, since CRLF checkouts are not changes. The parser and version are recorded; if the parser changes after anchoring, applicability is `UNKNOWN` (`stale_parser`), never `CHANGED`. CI has no PRISM installed, so the PRISM symbol tests skip there; run them locally with `prism-ctx`.
- **S03:** an anchor only establishes an assumption when its method equals the assumption's. No required assumptions means `UNKNOWN` (unknown dependency scope). Evidence whose source commit is not an ancestor of HEAD (squash, rebase, revert) is a limitation.
- **S04 (D17):** option (b): `parallax card import-decisions` creates draft cards with no assumptions; PRISM's files are only read.
- **S05:** `parallax card new|revise|conclude|withdraw|assume|evidence|show|list|check|lookup|conflicts|resolve|import-decisions|preview`. `parallax/cli.py` gained subcommand plumbing and one registration line (P2's hotspot). There is no `parallax repo register` / `task start` command yet (P2), so cards need a worktree registered through `capture.identity`. The MCP tools `parallax_card_lookup` and `parallax_card_propose` are served over stdio by `parallax card serve-mcp` (`cards/mcp_server.py`, standard library only). Lookups are logged as `deliberate` against the selected task's attempt and never spend the automatic budget. PRISM's own MCP server can register the same functions later if one server is preferred (D7).
- **S06/S07/S08:** eligibility is filtered before ranking with a fresh recorded applicability check. Budget limits default to 3 entries, 1,000 tokens and a 200-token control allowance per attempt; spending is summed from the delivery log. `parallax.hook` prints the framed delivery only with `parallax_cards` on and only where the adapter manifest supports the delivery point.
- **S09:** scope = normalised question. **S10:** field rules for `team`/`public` are a proposal for P6 (D9).
- **Phase gate:** deliberate lookup and all four P4 fixtures pass. Automatic delivery still needs Dhruv's B evaluation (P3 scorecard) before it can be turned on by default.


## Kickoff prompt (first session of P4)

```
Read docs/parallax/AGENTS.md, then docs/parallax/phases/P4-decision-cards-and-retrieval.md,
then docs/parallax/01-contracts.md §4.1. Read v5 §6 completely.
Then read prism/navigator/decision_memory.py and prism/writers/decisions.py.

We are on slice P4 · S01. First draft the contracts PR content for 002_cards.sql
(tables, immutability triggers, FTS5 table) and show it to me before writing code.
After I approve, implement SqliteCardStore with expected-revision conflicts that keep
the submitted proposal. Run ruff, mypy and pytest tests/parallax before each commit.
```
