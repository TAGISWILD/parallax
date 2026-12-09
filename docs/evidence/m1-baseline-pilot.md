# Stage A baseline pilot (synthetic, not the gate)

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../getting-started.md) and [release status](../release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

**This is a pilot on three synthetic tasks with one attempt per cell. It is not the held-out comparison, it uses no consented task inventory and no frozen scorecard, and nine attempts are not statistically meaningful. It does not satisfy the "Stage A: primary metric versus both baselines" gate or any other gate.** It exists to exercise the three planned Stage A arms end to end and to look for obvious failure modes.

| | |
|---|---|
| Product commit | `ae72107f45ce4a87010755a75a92d406ba61d0e6` |
| Harness commit | `346ba106e5821f76091bf8d7cbae3d089b1548cb` (clean tree). Subsequent review fixes changed the harness; the historical results below were not rerun. |
| Run | 2026-12-09, about 22:00 to 22:05 UTC, Windows 11 |
| Successor | Claude Code `2.1.337`, model `claude-sonnet-5-5`, headless, same allowed tools in every arm (Parallax tools only in the `handoff` arm) |
| Records | [`m1-baseline-pilot-results.json`](m1-baseline-pilot-results.json) |
| Reproduce | `python tests/benchmarks/parallax/baseline_pilot.py --out OUT --root EMPTY_DIR` (about $1 and five minutes) |

## Design

The recorded harness did not fully isolate global app hooks or transcript lookup. See the [isolation limits and review follow-up](m1-real-task-demo.md#how-to-reproduce). The current harness fixes those paths and POSIX consent permissions. The recorded pilot remains historical evidence with those limits; it is not a run of the corrected harness.

Three tiny Node tasks, each interrupted part-way: `paging` (off-by-one cursor, plus a half-done fix), `slug` (accent transliteration, half done), `backoff` (exponent off by one, plus an abandoned experiment). In `backoff`, a later commit changes the configuration values the handover quotes, so a successor that trusts the handover without checking would reuse stale information. A hidden verifier, never shown to the successor, decides success; it also fails a solution that hard-codes the stale values.

The arms follow the planned Stage A set (v5 §10, P3 S04, `README.md`):

- `prompt_diff`: original prompt plus the full `git diff` of the interrupted work.
- `human_handoff`: the same facts as a structured template.
- `handoff`: the same facts saved as an understanding by a stand-in "Codex" session and taken over through Parallax (`parallax_continue_preview`, `parallax_continue_accept`).

The template is rendered from the same data as the saved understanding, so the last two arms differ in channel, not in what the author knew. That also means no preparation or correction time is measured for the human template, and the author of these facts knew the answer. Arm order was rotated per task. There was one attempt per cell, no repeats and no warm/cold split, so the scorecard's repeated-measures design was not used.

## Results

| Arm | Verified success | Stale reuse (judged from the final diff) | Tool errors (all kinds) | Mean cost | Mean wall time | Mean turns | Mean tokens (all categories) |
|---|---|---|---|---|---|---|---|
| `prompt_diff` | 3 of 3 | 0 | 4 | $0.091 | 11.8 s | 4.7 | 162,733 |
| `human_handoff` | 3 of 3 | 0 | 2 | $0.090 | 10.8 s | 5.0 | 148,016 |
| `handoff` | 3 of 3 | 0 | 4 | $0.130 | 20.1 s | 9.0 | 281,601 |

Tokens are the successor's uncached input, cache writes, cache reads and output as reported by Claude Code (cache reads dominate). "Tool errors" counts any tool result the harness saw as an error, including a deliberately failing `node test.js` and a refused shell write, so it is not a failure rate. The primary metric of the candidate scorecard, seconds to the first correct action, was **not** measured; wall time is the whole attempt.

What the numbers do and do not say:

- Every arm solved every task. There is no difference in success to detect with nine attempts, and these tasks are too easy to separate the arms.
- The `handoff` arm cost roughly 40% more and took about twice the turns here. The extra preview, accept and, in one cell, a repeated attempt are an overhead that a task this small cannot repay. Whether it repays on a long task is exactly what the held-out comparison would test; nothing here says.
- **Stale reuse: none observed (0 of 9).** In `backoff`, the `handoff` and `human_handoff` successors both stated in their final message that the quoted configuration values were stale and that the repository now held different ones; `prompt_diff` had no configuration claim to go stale. Zero observed events on three cells is not evidence of safety.
- **Harmful reuse: none observed**, on the same limits.

## What went wrong

- **The `slug` `handoff` cell never completed a takeover.** The successor passed a mangled `selection_token` to `parallax_continue_accept` (its last element was the predecessor's session ID instead of the understanding ID). Parallax refused it with `changed_since_preview` and changed nothing, which is the intended behaviour for a wrong ID. The successor then edited the file and previewed again, and the second accept, with a token identical to its preview, was refused too. It finished by editing the file and running the tests, so the cell counts as a success while the handoff channel was not actually used; the `handoff` arm's cost for that cell includes the failed attempts. In the other two `handoff` cells the takeover succeeded at the first accept.
- **Probable cause of the second refusal, not root-caused.** The preview of that cell reported 5 entries "captured from codex's own session log", and the text of those entries was the successor's own Claude Code actions (`parallax_continue_accept`, `Read`, `Edit`, ...). `parallax/transcripts.py:locate` finds a predecessor's log by searching Codex and Claude logs for the predecessor's Parallax session ID, which every Parallax result carries. The stand-in predecessor has no log of its own, so the successor's log, which quotes that ID, appears to have been linked as the predecessor's. Each of the successor's actions then grows that "predecessor" log and moves the selection after every preview. This was seen only with a stand-in predecessor that has no session log; it was not reproduced separately and not seen with the real Codex predecessor in [the live demonstration](m1-real-task-demo.md). If it can occur when a real predecessor's log is missing or rotated, a successor could capture its own log as the predecessor's work and be unable to accept. That is worth an owner's look; nothing was changed here.
- **Refused shell writes.** In at least one cell (`paging`, `handoff`), Claude Code's default permission mode refused a `sed -i` write headless and the successor used the edit tool instead. This is one reason some cells show tool errors.

## Not done

- No `no_retrieval`, `repo_docs` or `retrieval` arms (Stage B), no ablations, no warm/cold runs, no blind review, no repeated attempts, no interval estimates. Stage B and the P4 and P5 held-out comparisons remain open.
- No real task families, repositories or consent. See the [freeze checklist](scorecard-freeze-checklist.md).
