"""Paired pilot estimates. Intervals resample whole task families."""

from __future__ import annotations

import math
import random
import sys
from collections import defaultdict
from collections.abc import Callable, Sequence
from pathlib import Path
from statistics import mean
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

with Path(__file__).with_name("scorecard.toml").open("rb") as stream:
    CARD = tomllib.load(stream)

Row = dict[str, Any]
Pair = tuple[Row, Row]


def interval(
    pairs: list[Pair], statistic: Callable[[Sequence[Pair]], float]
) -> tuple[float, float]:
    groups: dict[str, list[Pair]] = defaultdict(list)
    for pair in pairs:
        groups[pair[0]["family"]].append(pair)
    clusters = list(groups.values())
    if len(clusters) < 2:
        return -math.inf, math.inf
    rng = random.Random(CARD["seed"])
    draws = sorted(
        statistic([p for group in rng.choices(clusters, k=len(clusters)) for p in group])
        for _ in range(CARD["bootstrap_samples"])
    )
    tail = int(len(draws) * (1 - CARD["confidence"]) / 2)
    return draws[tail], draws[-tail - 1]


def tokens(row: Row) -> float:
    if row["status"] != "ok" or not row["verified"]:
        return max(float(CARD["token_limit"]), actual_tokens(row))
    return actual_tokens(row)


def actual_tokens(row: Row) -> float:
    return float(sum(row[k] for k in ("uncached_input", "cached_input", "output", "distillation")))


def seconds(row: Row) -> float:
    if row["status"] != "ok" or not row["verified"]:
        return float(CARD["timeout_s"])
    return float(row["first_correct_s"])


def savings(pairs: Sequence[Pair], cost: Callable[[Row], float]) -> float:
    baseline = sum(cost(b) for _, b in pairs)
    return (baseline - sum(cost(a) for a, _ in pairs)) / baseline if baseline else -math.inf


def weighted_savings(pairs: Sequence[Pair], overlap: float) -> float:
    costs = [0.0, 0.0]
    for flag, weight in [(True, overlap), (False, 1 - overlap)]:
        group = [pair for pair in pairs if pair[0]["overlap"] == flag]
        if not group:
            return -math.inf
        for i in (0, 1):
            costs[i] += weight * mean(tokens(pair[i]) for pair in group)
    return (costs[1] - costs[0]) / costs[1] if costs[1] else -math.inf


def harm_upper(groups: int, affected: int) -> float:
    """One-sided 95% exact upper bound on families with any harmful exposure."""
    if groups == affected:
        return 1.0
    low, high = 0.0, 1.0
    for _ in range(50):
        p = (low + high) / 2
        cdf = sum(
            math.comb(groups, k) * p**k * (1 - p) ** (groups - k) for k in range(affected + 1)
        )
        if cdf > 1 - CARD["confidence"]:
            low = p
        else:
            high = p
    return high


def compare(
    pairs: list[Pair], stage: str, overlap: float, *, evidence: Row | None = None
) -> dict[str, bool]:
    metrics = evidence if evidence is not None else {}

    def lower(name: str, population: list[Pair], stat: Callable[[Sequence[Pair]], float]) -> float:
        low, high = interval(population, stat)
        estimate = stat(population) if population else -math.inf
        metrics[name] = {
            k: v if math.isfinite(v) else None
            for k, v in (("estimate", estimate), ("lower", low), ("upper", high))
        }
        return low

    def success(row: Row) -> bool:
        return row["status"] == "ok" and bool(row["verified"])

    verification = lower(
        "verification", pairs, lambda ps: mean(int(success(a)) - int(success(b)) for a, b in ps)
    )
    gates = {"verification": verification >= -CARD["verification_loss"]}
    if stage == "A":
        gates["first_action"] = lower("first_action", pairs, lambda p: savings(p, seconds)) > 0
        gates["tokens"] = (
            lower("tokens", pairs, lambda p: savings(p, tokens))
            >= -CARD["secondary_token_regression"]
        )
        return gates
    for flag, name, limit in [
        (True, "overlap", CARD["overlap_savings"]),
        (False, "unrelated", -CARD["unrelated_overhead"]),
    ]:
        subset = [p for p in pairs if p[0]["overlap"] == flag]
        bound = lower(name, subset, lambda p: savings(p, tokens))
        gates[name] = bound >= limit if flag else bound > limit
    gates["weighted"] = lower("weighted", pairs, lambda p: weighted_savings(p, overlap)) > 0
    metrics["overlap_sensitivity"] = {
        str(weight): value if math.isfinite(value) else None
        for weight in (0.0, overlap, 0.5, 1.0)
        for value in [weighted_savings(pairs, weight)]
    }

    def precision(ps: Sequence[Pair]) -> float:
        total = sum(int(a["delivered"]) for a, _ in ps)
        return sum(int(a["relevant"]) for a, _ in ps) / total if total else 0.0

    gates["precision"] = lower("precision", pairs, precision) >= CARD["relevance_precision"]
    exposed = [a for a, _ in pairs if a["delivered"]]
    families = {a["family"] for a in exposed}
    gates["exposure"] = len(exposed) >= CARD["minimum_exposed_attempts"]
    metrics["exposed_attempts"] = len(exposed)
    metrics["exposure_rate"] = len(exposed) / len(pairs) if pairs else None
    metrics["harm_events"] = sum(len(a["harms"]) for a in exposed)
    for name, levels in (("major", {"major", "critical"}), ("any", {"minor", "major", "critical"})):
        affected = {
            a["family"] for a in exposed if any(e["severity"] in levels for e in a["harms"])
        }
        upper = harm_upper(len(families), len(affected))
        metrics[name + "_harm_upper"] = upper
        gates[name + "_harm"] = upper <= CARD[name + "_harm_upper"]
    gates["critical"] = not any(e["severity"] == "critical" for a, _ in pairs for e in a["harms"])
    return gates
