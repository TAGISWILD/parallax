# Scorecard freeze and held-out task checklist

> Public release: install `parallaxio` (command: `parallax`). See [getting started](../getting-started.md) and [release status](../release-status.md). This document retains its own design, operational or evidence scope; historical results do not imply current qualification.

**Status: not frozen.** This is a decision sheet for the three owners (Aashutosh, Atharva, Dhruv). Nothing here was approved, merged or tagged by whoever wrote it. The candidate is `tests/benchmarks/parallax/scorecard.toml`, version `p3-pilot-v1`, which still says "Candidate for owner review and a pre-evaluation Git tag." Issue [#33](https://github.com/TAGISWILD/parallax/issues/33) requires the scorecard and the held-out tasks to be frozen before any comparison is run. Until then no result in this repository is a gate result.

Sources: `scorecard.toml`, `scoring.py`, `run.py` (`schedule`, `plan`), `tasks/README.md`, v5 §10, P3 slices S03 and S06.

## 1. What the owners must confirm in the scorecard

| Key | Candidate | Meaning in the code | Owners decide |
|---|---|---|---|
| `primary` | `seconds_to_first_correct_action` | Stage A passes the first-action gate when the lower end of the 95% interval of the time saving versus each baseline is above 0. Failed or unverified attempts count as `timeout_s`. | Time or tokens (v5 allows one). The candidate picks time. |
| `timeout_s` | 900 | Cost of a failed or timed-out attempt in the time metric. | Common ceiling. |
| `token_limit` | 32000 | Cost of a failed attempt in the token metric (or its actual use if larger). | Common ceiling. |
| `secondary_token_regression` | 0.05 | Lower interval end of the token saving must be at least -5%. | Margin. |
| `verification_loss` | 0.02 | Lower interval end of the verified-success difference must be at least -2 points. | Margin. |
| `repeats` | 3 | Repeats per task, cache stratum and arm. | Pilot size. |
| `overlap_savings` | 0.20 | Stage B: at least 20% token saving on overlapping tasks (lower end). | v5 value; confirm. |
| `unrelated_overhead` | 0.10 | Stage B: overhead on unrelated tasks must stay under 10%. | v5 value; confirm. |
| `relevance_precision` | 0.70 | Stage B: lower end of precision at least 70%. | v5 value; confirm. |
| `minimum_exposed_attempts` | 30 | Stage B: at least 30 attempts that delivered something. | Confirm. |
| `critical_events_allowed` | 0 | Not read by the scorer: `scoring.py` hard-codes that any critical event fails the `critical` gate. Keep the key only if it is meant as documentation. | Confirm or remove. |
| `major_harm_upper`, `any_harm_upper` | 0.05, 0.10 | Exact one-sided 95% upper bound over independent exposed task families. | Confirm (see section 2). |
| `hook_p95_ms`, `store_soft_cap_mib` | 1000, 512 | Not read by the scorer. They mirror `HOOK_BUDGET_MS` and `DB_SOFT_CAP_BYTES` in `parallax/store/limits.py`, which are checked by their own tests. | Confirm they are the frozen operating budgets (decision D6 is still "open"). |
| `bootstrap_samples`, `seed`, `confidence` | 2000, 3119, 0.95 | Cluster bootstrap over whole task families. Fewer than two families gives an unbounded interval, which fails every gate. | Confirm the interval method. |
| `observed_platforms` | Windows | Evidence is Windows only. Decision D2 says macOS and Linux are the intended platforms and is still open. | Supported platforms. |
| `adapter_versions` | `claude_code/2.1.247`, `codex/0.141.0` | The pinned versions of decision D1. See below. | Re-pin or re-qualify. |
| `supported_workload` | "Release scope awaits task intake." | Free text. Must name the workload the claim covers. | Write it after task intake. |

**Pinned versus installed versions.** The pins in `scorecard.toml` and D1 (Claude Code 2.1.247, Codex 0.141.0) are not the versions installed on the machine that produced [the real-task demonstration](m1-real-task-demo.md) (Claude Code 2.1.337 and Codex CLI 0.162.1). v5 §2 requires a new adapter version to be re-qualified before its capture or delivery path is enabled. Exact-version recordings exist for Claude Code 2.1.317 and Codex 0.161.0 (macOS) and a provisional Codex 0.162 set, but none matches either installed build. Decide whether to pin the versions the evaluation will really run or to re-qualify them first.

**Stage B workload.** Stage B also needs a separate JSON file `{"overlap": <0..1>, "source": "<where the estimate comes from and how it was sampled>"}`, frozen before held-out runs (`run.py plan ... B ... --workload`). Its digest is recorded in the plan.

## 2. What the numbers imply for the pilot size

With harm bounded by an exact upper limit over independent exposed families, zero observed events are not enough on a small cohort:

| Independent exposed families, zero harm events | Upper bound |
|---|---|
| 4 | 0.527 |
| 12 | 0.221 |
| 29 | 0.098 (first count that meets `any_harm_upper = 0.10`) |
| 59 | 0.0495 (first count that meets `major_harm_upper = 0.05`) |

So a twelve-task pilot cannot pass the Stage B automation harm gates even with no observed harm, as `tests/benchmarks/parallax/README.md` already says. Stage A does not use a harm bound. The owners should decide now whether automation is evaluated at pilot size (and held, expectedly) or only after a larger intake. The numbers above come from `scoring.harm_upper` and are reproducible with `python -c "from tests.benchmarks.parallax.scoring import harm_upper; print(harm_upper(12, 0))"`.

## 3. Held-out task inventory requirements

`run.py plan` rejects an inventory unless all of the following hold (`schedule` in `run.py`). They are the minimum, not a recommendation of sufficiency.

- A JSON array of at least **12 unique tasks** across at least **3 repositories** (PRISM, Tandem and a third repository, per `tasks/README.md`).
- Every record has non-empty `id`, `repository`, `family`, `size`, `prompt`, `verification` (an executable command), `expected` and `consent_ref`, a full 40- or 64-hex starting `commit`, `split` of `development` or `heldout`, and boolean `overlap` and `switch`.
- **Consent:** `consent_ref` must point to an actual permission record from the repository owner or the person whose task it is. Tasks whose consent is not on record are not included. Sensitive task material stays in the team's approved storage; only references go into the inventory.
- **Families and sizes:** describe each task by family (bug fix, refactor, feature, test repair, config) and size. The split is by whole family and whole repository before any tuning: a family or repository may not appear in both splits. When a family spans repositories, assign the connected group together. With only three repositories, the held-out split can hold at most two of them, and the development split at least one.
- **Occurrences:** `switch` and `overlap` are the naturally occurring facts, not chosen by the evaluator. Unknown occurrences need follow-up before inclusion.
- **Enough families:** the held-out split needs at least two independent families for any interval to exist, and enough examples in both overlap strata for Stage B (`weighted_savings` returns minus infinity if either stratum is empty). Collect more tasks if it does not.
- **Provenance:** record the selection dates, the source workload and the frequency estimates with the inventory.

Size of one run: each held-out task is scheduled for 2 cache strata x 3 repeats x 3 arms = 18 Stage A attempts (`prompt_diff`, `human_handoff`, `handoff`). Stage B uses `retrieval`, `no_retrieval`, `repo_docs`.

## 4. How to freeze and tag

1. Owners confirm or edit the values in section 1, in a pull request that touches only `tests/benchmarks/parallax/scorecard.toml` (and, for Stage B, the workload file). Change `version` from `p3-pilot-v1` and the header comment.
2. All three owners approve the pull request. Record who approved in the PR and in `build docs/gates.md` (M1, "Stage 0 scorecard frozen" row), with the merge commit SHA.
3. After merge, an owner tags the merge commit before any held-out run, for example `git tag -a scorecard-p3-v1 -m "Frozen evaluation scorecard" <merge-sha>` and `git push origin scorecard-p3-v1`.
4. Prepare `tasks.json` with the real inventory in approved storage. Run `python tests/benchmarks/parallax/run.py plan tasks.json A heldout > plan.json`. The plan stores the SHA-256 of the scorecard and of the inventory; `arm` and `score` refuse to run if either changes afterwards. Record both digests in `gates.md`.
5. Do not tune on the held-out split. Development tasks are where measurement systems and the harness are prepared.

**Line-ending hazard found while preparing this sheet.** The digest is SHA-256 of the file bytes (`run.py digest`). On a Windows checkout with `core.autocrlf=true` and no `.gitattributes`, `scorecard.toml` hashes differently from the committed blob (`a22cf785...` in the working tree against `a989e64e...` committed, measured on the demo machine). A plan made on one machine would then fail "scorecard changed since scheduling" on another. Before freezing, either add a `.gitattributes` rule pinning `tests/benchmarks/parallax/scorecard.toml` (and the inventory) to LF, or make `digest` normalize line endings, and compute the recorded digest from the tagged blob. This was not changed here.

## 5. What is still missing for the gate

Frozen scorecard; a consented inventory of at least twelve tasks on three repositories; the held-out Stage A runs (and Stage B runs, ablations and the hosted-provider decision for P4 and P5, which is outside this sheet); blind review of the outcomes; and a recorded result per baseline in `gates.md`. The small synthetic pilot in [m1-baseline-pilot.md](m1-baseline-pilot.md) does not substitute for any of these.
