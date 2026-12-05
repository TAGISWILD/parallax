"""v5 §11 A/B · Synthetic release scoring."""

from __future__ import annotations

import pytest

from tests.benchmarks.parallax.scoring import Pair, Row, compare, harm_upper, weighted_savings


def attempt(family: str, time: int, cost: int, overlap: bool) -> Row:
    return dict(
        family=family,
        first_correct_s=time,
        uncached_input=cost,
        cached_input=0,
        output=0,
        distillation=0,
        status="ok",
        verified=True,
        overlap=overlap,
        delivered=1,
        relevant=1,
        harms=[],
    )


def test_either_baseline_can_hold_handoff() -> None:
    for baseline_time, expected in [(110, True), (90, False)]:
        pairs = [
            (attempt(f, 100, 100, True), attempt(f, baseline_time, 100, True)) for f in ("a", "b")
        ]
        assert all(compare(pairs, "A", 0.1).values()) is expected


def test_weighted_loss_and_zero_observed_harm() -> None:
    pairs: list[Pair] = [
        (attempt(f, 100, 80 if overlap else 109, overlap), attempt(f, 100, 100, overlap))
        for f in ("a", "b")
        for overlap in (True, False)
    ]
    assert weighted_savings(pairs, 0.1) == pytest.approx(-0.061)
    checks = compare(pairs, "B", 0.1)
    assert checks["overlap"] and checks["unrelated"]
    assert not checks["weighted"] and not checks["major_harm"]
    assert harm_upper(2, 0) == pytest.approx(1 - 0.05**0.5)


def test_inconclusive_and_critical_cases_hold() -> None:
    pairs = [
        (attempt(f, t, 70, True), attempt(f, 100, 100, True)) for f, t in (("a", 30), ("b", 120))
    ]
    assert not compare(pairs, "A", 0.5)["first_action"]
    pairs[0][0]["harms"] = [{"severity": "critical", "decision": "d1", "consequence": "disclosure"}]
    assert not compare(pairs, "B", 0.5)["critical"]
