"""Offline replay of a sanitized, ordered hook scenario."""

from __future__ import annotations

import json
from pathlib import Path

from parallax.adapters import registry
from parallax.contracts.clock import FakeClock, use_clock
from parallax.contracts.records import CapturedEvent

ROOT = Path(__file__).parent / "adapters"


def replay(adapter: str, version: str, scenario: str, *, root: Path = ROOT) -> list[CapturedEvent]:
    implementation = registry.get(adapter)
    for part in (version, scenario):
        if not part or part in (".", "..") or any(c in part for c in "/\\:"):
            raise ValueError("expected a fixture name")
    path = root / adapter / version / f"{scenario}.jsonl"
    events: list[CapturedEvent] = []
    with path.open(encoding="utf-8") as stream, use_clock(FakeClock()):
        for number, line in enumerate(stream, 1):
            row = json.loads(line)
            if not (
                isinstance(row, dict)
                and isinstance(row.get("hook"), str)
                and isinstance(row.get("payload"), dict)
            ):
                raise ValueError(f"invalid fixture row {number}")
            events.extend(implementation.normalise(row["hook"], row["payload"]))
    return events
