# Parallax decisions log

Record each decision once: the date, what was decided, who agreed, and what it replaces. Newest at the bottom. Agents treat decided items as fixed.

## P0 decisions (needed before phase code; from v5 §12)

| # | Question | Proposal | Decision | Date | Agreed by |
|---|---|---|---|---|---|
| D1 | Two adapters for the first release | Claude Code and Codex, if P3 qualifies them | _open_ | | |
| D2 | Supported platforms | macOS and Linux; Windows best-effort for capture | _open_ | | |
| D3 | Capture allowlist and default exclusions | `DEFAULT_ALLOWED_FIELDS` and `DEFAULT_EXCLUDE_GLOBS` in 01-contracts §3.3; request text off by default | _open_ | | |
| D4 | Attempt lifecycle | Resume within the same task keeps the attempt and budget; a new attempt only via `parallax task retry` or an explicit replacement request | _open_ | | |
| D5 | Local schema v1 | 01-contracts §5 | _open_ | | |
| D6 | Local operational limits | DB 512 MiB soft cap, WAL checkpoint at 64 MiB, busy timeout 250 ms in hooks / 5 s in CLI, event retention 30 days, pinned handoffs never pruned | _open_ | | |
| D7 | Where Parallax code lives | `parallax/` package inside the `prism` repo, shipped in `prism-ctx`, off by default | _open_ | | |
| D8 | App-data directory | `<prism config_home()>/parallax/` with owner-only permissions, overridable by `PARALLAX_HOME` | _open_ | | |

## Before P5 dispatch

| # | Question | Options | Decision | Date |
|---|---|---|---|---|
| D16 | Hosted distillation versus PRISM's "no API keys, never calls a model" principle | (a) optional extra, off by default, `SECURITY.md` updated; (b) local models only; (c) evaluation harness only | _open_ | |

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
