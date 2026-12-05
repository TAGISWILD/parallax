from __future__ import annotations

from typing import Any

import pytest

from parallax.distill.ablations import ARMS, report


def rows() -> list[dict[str, Any]]:
    return [
        {
            "task_id": str(i),
            "repository": "heldout",
            "family": "fixture",
            "split": "held_out",
            "arm": arm,
            "success": True,
            "benefit_usd": float(n),
            "local_compute_usd": 0.1,
            "review_usd": 0.2,
            "model_usd": 0.0,
            "distillation_tokens": 0,
            "cache": "cold",
            "arm_order": list(ARMS[i % 4 :] + ARMS[: i % 4]),
            "blinded_review": True,
        }
        for i in range(20)
        for n, arm in enumerate(ARMS)
    ]


def test_fixture_cost_accounting_never_auto_enables_or_claims_m2() -> None:
    result = report(rows(), {"training"})
    assert len(result["comparisons"]) == 3
    assert all(r["evidence_supports_addition"] for r in result["comparisons"])
    assert not any(r["default_enabled"] for r in result["comparisons"])
    assert result["gate"].startswith("pending")


def test_task_pairing_and_train_overlap_are_rejected() -> None:
    with pytest.raises(ValueError):
        report(rows()[:-1], set())
    with pytest.raises(ValueError):
        report(rows(), {"heldout"})
    bad = rows()
    bad[0]["review_usd"] = float("nan")
    with pytest.raises(ValueError):
        report(bad, set())


@pytest.mark.parametrize("field,value", [("repository", {}), ("cache", [])])
def test_malformed_metadata_fails_validation_without_a_type_error(field: str, value: Any) -> None:
    data = rows()
    data[0][field] = value
    with pytest.raises(ValueError):
        report(data, set())
