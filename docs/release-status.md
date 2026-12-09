# Public release status

Snapshot: 10 December 2026. Distribution: `parallaxio` **0.0.1**. Command/import: `parallax`. Contract schema: **v15**. This page separates the initial package release from unfinished qualification and evaluation.

## Available

- Public PyPI wheel and source distribution, Python 3.10+.
- Private local SQLite ledger, task selection, checkpoints and explicit atomic continuation.
- Agent-authored understanding with revision IDs, stale-write checks, withdrawal and sharing controls.
- MCP setup targets for Codex, Claude Code / Claude app Code tab, and Antigravity variants. Setup backs up changed config files and prints a plan before applying changes.
- Bounded native repository structure context, supported transcript capture and handoff evidence retrieval with explicit boundaries.
- Optional cards, local-only model distillation and a Tandem team-sync client; these are not required for local use and are not enabled by the first-use guide.

The public-PyPI package was installed without cache into a new Python 3.12 environment on macOS. CLI version/help, a fresh v15 store, SQLite integrity and foreign-key checks passed. Wheel/source hashes matched the artifacts built from the `v0.0.1` tag at `a4bd7551f0bca3f187f5c1ab6567dc5b4bc2def1`. Later evidence-harness work merged separately; the tag is not a moving pointer to main.

## Evidence and unfinished work

The final PR #46 branch passed 1,566 tests with 10 skips locally, plus Ruff and both mypy runs. The M1 fixture selection passed 34 tests. These are local results, not hosted CI results or completion of the evaluation gates.

| Area | Remaining requirement |
| --- | --- |
| Hosted CI | GitHub Actions is blocked by account billing/spending restrictions. Restore it and run checks on the release/main commits. |
| Live runtime | Reconnect and verify actual installed Codex/Claude app sessions against the intended runtime/store; a package upload does not upgrade them. See issue #32. |
| M0 / contracts | Record required owner approvals/freeze evidence. |
| M1 / handoff evaluation | Freeze the scorecard, obtain consented held-out tasks, complete the prescribed live demonstration and compare against both baselines. |
| M2 / cards and distillation | Resolve the missing registered B2 fixture files and run held-out lookup/automation/ablation evaluations. |
| M3 / team deployment | Complete hosted Stage C and staging restore/recovery evidence. Local fixtures do not establish the full recovery window. |
| App/platform support | Qualify exact host versions and real app/platform paths. Installed tools and synthetic fixtures alone are insufficient. |

The real Codex-to-Claude task demo and nine-attempt synthetic pilot are bounded evidence. The pilot is not meaningful proof of benefit and does not close a gate. Do not claim measured time savings, universal app support, complete capture, full private-thought recovery or production recovery readiness.

See [gates and evidence](../build%20docs/gates.md) for the detailed record. Older phase/proposal documents retain the assumptions and statuses from their own revisions; use [getting started](getting-started.md) for current installation instructions.
