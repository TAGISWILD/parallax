"""Paired ablation accounting; a report is evidence, never an automatic gate pass."""

from __future__ import annotations

import math
import random
from collections import defaultdict
from itertools import pairwise
from typing import Any

ARMS = ("no_retrieval", "retrieval", "distilled_drafts", "vectors")
COSTS = ("local_compute_usd", "review_usd", "model_usd")


def report(
    rows: list[dict[str, Any]], training_repositories: set[str], *, seed: int = 0
) -> dict[str, Any]:
    if (
        not isinstance(rows, list)
        or not rows
        or len(rows) > 100000
        or not all(isinstance(r, dict) for r in rows)
    ):
        raise ValueError("provide bounded held-out paired observations")
    tasks: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        required = {
            "task_id",
            "repository",
            "family",
            "split",
            "arm",
            "success",
            "benefit_usd",
            *COSTS,
            "distillation_tokens",
            "cache",
            "arm_order",
            "blinded_review",
        }
        if (
            set(row) != required
            or row["split"] != "held_out"
            or not isinstance(row["repository"], str)
            or row["repository"] in training_repositories
        ):
            raise ValueError("invalid, tuning-overlapping or non-held-out observation")
        if not all(
            isinstance(row[k], str) and row[k] for k in ("task_id", "repository", "family", "arm")
        ):
            raise ValueError("observation identities must be nonempty text")
        if (
            row["arm"] not in ARMS
            or type(row["success"]) is not bool
            or row["blinded_review"] is not True
        ):
            raise ValueError("unknown arm or unblinded/invalid outcome")
        if (
            not isinstance(row["cache"], str)
            or row["cache"] not in {"warm", "cold"}
            or not isinstance(row["arm_order"], list)
            or not all(isinstance(a, str) for a in row["arm_order"])
            or sorted(row["arm_order"]) != sorted(ARMS)
        ):
            raise ValueError("cache condition and complete arm order required")
        for name in ("benefit_usd", *COSTS):
            if type(row[name]) not in (int, float) or not math.isfinite(row[name]) or row[name] < 0:
                raise ValueError("benefits and costs must be finite nonnegative measured values")
        if type(row["distillation_tokens"]) is not int or row["distillation_tokens"] < 0:
            raise ValueError("invalid distillation token measurement")
        key = row["task_id"] + ":" + row["cache"]
        if row["arm"] in tasks[key]:
            raise ValueError("duplicate task/cache/arm observation")
        tasks[key][row["arm"]] = row
    for arms in tasks.values():
        if set(arms) != set(ARMS):
            raise ValueError("each task/cache needs all four paired arms")
        first = next(iter(arms.values()))
        if any(
            any(r[k] != first[k] for k in ("repository", "family", "cache", "arm_order"))
            for r in arms.values()
        ):
            raise ValueError("paired task metadata differs")
    groups: dict[str, list[dict[str, dict[str, Any]]]] = defaultdict(list)
    for arms in tasks.values():
        first = next(iter(arms.values()))
        groups[first["cache"]].append(arms)
    result = []
    for cache, pairs in sorted(groups.items()):
        for before, after in pairwise(ARMS):
            net = []
            success = []
            for arms in pairs:
                a, b = arms[before], arms[after]
                net.append(
                    (b["benefit_usd"] - sum(b[c] for c in COSTS))
                    - (a["benefit_usd"] - sum(a[c] for c in COSTS))
                )
                success.append(int(b["success"]) - int(a["success"]))
            rng = random.Random(seed)

            def interval(
                values: list[float] | list[int], rng: random.Random = rng
            ) -> tuple[float, float]:
                samples = sorted(
                    sum(rng.choices(values, k=len(values))) / len(values) for _ in range(1000)
                )
                return samples[24], samples[974]

            net_ci = interval(net)
            success_ci = interval(success)
            result.append(
                {
                    "cache": cache,
                    "before": before,
                    "after": after,
                    "paired_tasks": len(pairs),
                    "net_usd_interval": net_ci,
                    "success_delta_interval": success_ci,
                    "evidence_supports_addition": len(pairs) >= 20
                    and net_ci[0] > 0
                    and success_ci[0] >= 0,
                    "default_enabled": False,
                }
            )
    return {
        "schema_version": 1,
        "bootstrap_seed": seed,
        "comparisons": result,
        "gate": "pending frozen P3 scorecard, workload weights and independent review",
        "limitations": [
            "task bootstrap is not repository-cluster inference",
            "declared measurements are not independently verified",
            "no model or vector benefit is assumed",
        ],
    }
