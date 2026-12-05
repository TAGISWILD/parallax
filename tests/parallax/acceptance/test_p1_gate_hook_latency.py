"""P1 phase gate: hook overhead with Parallax enabled stays within the D6 budget at p95
when replaying the adapter fixtures (end to end: store, policy, checkpoint, observation)."""

from __future__ import annotations

import json
import statistics
import time
from pathlib import Path
from typing import Any

from parallax.capture.ingest import ingest_hook
from parallax.store.limits import HOOK_BUDGET_MS, HOOK_SCAN_BUDGET_MS
from tests.parallax.acceptance.conftest import Capture

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "adapters" / "claude_code"


def test_hook_p95_within_budget(capture: Capture) -> None:
    docs = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(FIXTURES.rglob("*.json"))]
    timings: list[float] = []
    for round_no in range(4):
        for doc in docs:
            payload: dict[str, Any] = {
                **doc["payload"],
                "cwd": str(capture.repo.path),
                "session_id": f"latency-{round_no}",
            }
            start = time.perf_counter()
            result = ingest_hook(
                doc["hook"], payload, background=False, scan_budget_ms=HOOK_SCAN_BUDGET_MS
            )
            timings.append((time.perf_counter() - start) * 1000)
            assert result.status == "captured", (doc["hook"], result)
    p95 = statistics.quantiles(timings, n=20)[-1]
    print(
        f"\nhook latency over {len(timings)} runs: median {statistics.median(timings):.1f} ms, p95 {p95:.1f} ms"
    )
    assert p95 < HOOK_BUDGET_MS
