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
| M3 | Stage C: access matrix, replay, rebuild, restore, purge targets, 95% within 5 s | _pending_ | | | | |

On 2026-12-05, all 34 registered M1 tests passed locally on Windows after integrating upstream revision `8b7057c`. The standard `python tests/benchmarks/parallax/gate.py M1` command covered the scripted demo and offline export. M1 still requires CI on the final commit, a frozen scorecard, the held-out comparison, and a recorded live demo.
