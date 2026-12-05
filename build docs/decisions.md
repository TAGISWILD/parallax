# Parallax decisions log

Record each decision once: the date, what was decided, who agreed, and what it replaces. Newest at the bottom. Agents treat decided items as fixed.

## P0 decisions (needed before phase code; from v5 §12)

| # | Question | Proposal | Decision | Date | Agreed by |
|---|---|---|---|---|---|
| D1 | Two adapters for the first release | Claude Code and Codex, if P3 qualifies them | Evaluation pins: Claude Code 2.1.247 and Codex CLI 0.141.0, observed on Windows. Release/platform approval remains open. | 2026-12-05 | |
| D2 | Supported platforms | macOS and Linux; Windows best-effort for capture | _open_ | | |
| D3 | Capture allowlist and default exclusions | `DEFAULT_ALLOWED_FIELDS` and `DEFAULT_EXCLUDE_GLOBS` in 01-contracts §3.3; request text off by default | _open_ | | |
| D4 | Attempt lifecycle | Resume within the same task keeps the attempt and budget; a new attempt only via `parallax task retry` or an explicit replacement request | _open_ | | |
| D5 | Local schema v1 | 01-contracts §5 | _open_ | | |
| D6 | Local operational limits | DB 512 MiB soft cap, WAL checkpoint at 64 MiB, busy timeout 250 ms in hooks / 5 s in CLI, event retention 30 days, pinned handoffs never pruned | _open_ | | |
| D7 | Where Parallax code lives | `parallax/` package inside the `prism` repo, shipped in `prism-ctx`, off by default | Standalone `parallax` repo, package `parallax-ctx`, off by default. Hook wiring into `prism/hooks/` and `prism/integrations/` (P1 S06 to S08) becomes a small follow-up PR in the `prism` repo. Pending Atharva and Dhruv | 2026-12-05 | Aashutosh |
| D8 | App-data directory | `<prism config_home()>/parallax/` with owner-only permissions, overridable by `PARALLAX_HOME` | _open_ | | |

## Before P5 dispatch

| # | Question | Options | Decision | Date |
|---|---|---|---|---|
| D16 | Hosted distillation versus PRISM's "no API keys, never calls a model" principle | (a) optional extra, off by default, `SECURITY.md` updated; (b) local models only; (c) evaluation harness only | (b) Local models only; literal-loopback HTTP, no API keys, explicit per-model/provider consent; no hosted transport | 2026-12-05 (Atharva) |

## Before P6 (v5 §12, "before Stage C")

| # | Question | Decision | Date |
|---|---|---|---|
| D9 | Publication and review roles | _open_ | |
| D10 | Deletion scope and retention targets (numbers) | _open_ | |
| D11 | Commit-safe feed protocol (pilot: workspace feed lock) | _open_ | |
| D12 | Tested recovery point for backups | _open_ | |

## Before automatic reuse (Stage D)

| # | Question | Decision | Date |
|---|---|---|---|
| D13 | Applicability procedures per supported scope | _open_ | |
| D14 | Harm severity limits | _open_ | |
| D15 | Final evaluation scorecard | _open_ (frozen by P3 for A and B) | |

## Later decisions

<!-- Add new rows as decisions are made. -->

| # | Question | Decision | Date | Agreed by |
|---|---|---|---|---|
| D17 | P4 · S04: cards versus PRISM decision memory | Option (b): PRISM decisions stay as they are; cards are separate, with a one-way import that creates draft cards with `UNKNOWN` applicability | 2026-12-05 | Aashutosh |
| D18 | Numbering of the cards schema | `003_cards.sql`, contract v3, stacked on PR #3 (v2). P4 merges after #3 | 2026-12-05 | Aashutosh |

Note (2026-12-05): the P0 code implements the *proposal* values for D3, D4, D5 and D8 as defaults (`parallax/contracts/policy.py`, `store.py`, `schema/local_v1.sql`, `PARALLAX_HOME`). Accepting them only means filling in the Decision column; changing them means a contracts PR.

## P2 delivery default proposal (D17)

| # | Question | Proposal / local implementation | Decision | Date | Agreed by |
|---|---|---|---|---|---|
| D17 | Session-start handoff delivery | Notice only; no full packet at session start. Include task/checkpoint identity only when approved for the exact destination. Full fields require explicit resume plus field approval and exclusions. S04 implements this conservative default; live hook wiring remains disabled/pending qualification. | _open — team agreement pending_ | 2026-12-05 | |

## Working notes (D19)

| # | Question | Decision | Date | Agreed by |
|---|---|---|---|---|
| D19 | How does an agent's thinking reach the next agent? | Opt-in **working notes**: the agent's own stated summary, not hidden reasoning (v5 §4 still holds). (1) Automatic, only with `parallax_notes` on: the `last_assistant_message` that the pinned hosts send in `Stop`/`StopFailure` (Claude Code sends it even when rate limited). No transcript files are read. (2) Explicit, always available when Parallax is on: `parallax note add` or the `parallax_handoff_note` MCP tool, for any agent. Notes are redacted before persistence (secrets, outside and excluded paths), capped at 4,000 characters, immutable, and delivered only when the `notes` field is approved for the destination; egress exclusions apply again. Contract v6 (`006_working_notes.sql`). | 2026-12-06 | Aashutosh; pending Atharva and Dhruv |
