# Paired pilot

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../../../docs/getting-started.md) and [release status](../../../docs/release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

The operator uses the same qualified adapter build, starting commit, original task, worktree state, resource limits and verification procedure for the three arms in a block. Use a fresh checkout of the paired commit per attempt, recreate the recorded interruption state, and run the recorded verification command. Keep independent warm and cold cache runs. Prepare measurement systems on development tasks first.

| Arm | Procedure |
|---|---|
| `prompt_diff` | Give the successor the original prompt and the full agreed Git diff (capture staged and working changes consistently). Keep ordinary checkout inspection available. |
| `human_handoff` | A developer familiar with the departing session writes the goal, selected revision, work done, staged/unstaged/untracked state, commands, test outcomes, ambiguities and next verification step. Include preparation and correction time. |
| `handoff` | Resume through the integrated Parallax CLI at the same interruption point. Preserve the rendered handoff and its omissions. |
| `no_retrieval` | Use the same task and model with decision retrieval disabled. |
| `repo_docs` | Provide ordinary repository documentation at the paired commit and permit normal lookup. Record reading and search effort. |
| `retrieval` | Enable the candidate private retrieval route in the same checkout and log each exposure and relevance judgment. |

Prepare the [task inventory](tasks/README.md). From the repository root run the following commands for each stage and split. Keep the plan private from reviewers.

```text
python tests/benchmarks/parallax/run.py plan tasks.json A development > plan.json
python tests/benchmarks/parallax/run.py arm plan.json tasks.json ATTEMPT_ID CHECKOUT
python tests/benchmarks/parallax/run.py review plan.json measurements.json > blind.json
python tests/benchmarks/parallax/run.py score plan.json measurements.json reviews.json > report.json
```

For Stage B, add `--workload workload.json` to the plan command. Supply a separate JSON record with `overlap` as a number from 0 to 1 and `source` identifying the target workload, measurement window, and sampling method. Freeze that estimate before running held-out attempts. The plan and report retain the measured weight, its source, and the input SHA-256 digest. Task-level overlap flags still define the comparison groups.

`arm` verifies the task-inventory digest and the actual checkout commit, then emits the successor input. For the human template, product handoff, documentation and retrieval arms, pass the prepared text file with `--artifact`. The prompt-plus-diff arm reads the index and working tree separately. The operator runs the selected agent in the prepared environment and captures usage and verification evidence.

Execute attempts in plan order. Each measurement is a JSON object in an array, keyed by the attempt's opaque `id`, with the observed starting `commit`, `status` (`ok`, `failed`, or `timeout`), `uncached_input`, `cached_input`, `output`, `distillation`, `first_correct_tokens`, `manual_correction_s`, `publication_review_s`, `local_cpu_s`, `wall_s` and `turns`. Keep token categories disjoint; record added distillation separately. Supply arm-neutral `review_evidence` containing timed actions, verification output and opaque decision references. Remove arm and product names from evidence before export.

The reviewer receives only the shuffled-by-opaque-ID evidence sheet. Return an array keyed by `id` with `verified`, `first_correct_s`, `delivered`, `relevant`, and `harms`. Each harm records its exposed `decision`, observable `consequence` and `severity` (minor correction, major incorrect action, or critical disclosure/destructive action). Use zero for an unobserved action on a failed attempt. Apply common time/token ceilings to unsuccessful attempts and retain their actual resource use. Resolve disputed judgments before joining labels.

For native Codex transcripts, run PRISM's existing `python -m tests.benchmarks.agent_measure TRANSCRIPT --output summary.json` in the PRISM checkout. Import its measurements here with `python tests/benchmarks/parallax/run.py usage summary.json`. The importer subtracts cached tokens from total input once. Record other resource and operator measurements separately. [PRISM measurement implementation](https://github.com/Aashutosh-Mahajan/prism/blob/main/tests/benchmarks/agent_measure.py)

The candidate scorecard counts first correct action only on verified successful attempts. Compare each baseline and cache condition separately. Percentile intervals resample entire task families, keeping repeated attempts and both arms together. For harm, the exact upper bound uses independent exposed families with any event of the given severity; repeated trials within a family add no independent safety evidence. A twelve-task pilot may therefore hold automatic reuse even with zero observed harm. Confirm the candidate margins and workload with the owners, merge and tag the scorecard, then reuse its digest for held-out runs. A statistical pass still requires the acceptance fixtures, operating budgets and recorded demo.

## Handoff evidence comparison (inputs only)

`evidence_arms.py` renders the three successor inputs for one accepted handoff in a store you control: the existing handoff alone, plus the evidence brief, plus the brief and a note that `parallax_handoff_search` is available.

```text
python tests/benchmarks/parallax/evidence_arms.py --cwd CHECKOUT --handoff HANDOFF_ID --out DIR
```

It runs no agent and records no result. Scoring this comparison needs a stage in `run.py` and agreed scorecard margins; the scorecard is frozen and shared, so neither is added here. See `docs/handoff-evidence.md`.

## Real-task demonstration and synthetic pilot

`real_task_demo.py` hands one task between two real apps (Codex, then Claude Code) in a sandbox and runs the deterministic negative, ownership, stale-checkpoint and privacy cases through the real MCP server. `baseline_pilot.py` runs a small synthetic-task pilot of the three Stage A arms. Both use `demo_support.py`, which creates a throwaway repository and private `PARALLAX_HOME` under `--root`. App launches disable non-managed hooks and set `PARALLAX=0`, while fallback Parallax paths are pinned to the sandbox. Explicit MCP children enable Parallax and use a synthetic home for transcript lookup. The apps retain their normal sign-in and session logs; provider-managed hooks remain subject to host policy. No authentication files are copied. They are not part of the scored `run.py` flow and do not replace the held-out comparison. A failed live demonstration returns nonzero and records the failed milestones without certifying a gate.

```text
python tests/benchmarks/parallax/real_task_demo.py protocol --out OUT   # no model; also run by pytest
python tests/benchmarks/parallax/real_task_demo.py live --out OUT       # needs signed-in codex and claude; spends tokens
python tests/benchmarks/parallax/real_task_demo.py all --out OUT
python tests/benchmarks/parallax/baseline_pilot.py --out OUT            # about $1; Claude Code only
```

`--root DIR` (empty or new) keeps the sandbox somewhere you choose. Codex runs with `-m gpt-6.1-sol` by default (`--codex-model` to change it); Claude Code uses its configured model unless `--claude-model` is given. Recorded runs and their limits: `docs/evidence/m1-real-task-demo.md` and `docs/evidence/m1-baseline-pilot.md`.
