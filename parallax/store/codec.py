"""JSON encoding of nested record parts stored in TEXT columns."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from parallax.contracts.records import (
    ActionOutcome,
    EventKind,
    FieldValue,
    Outcome,
    PlanSnapshot,
    TestRun,
)


def dumps(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def encode_fields(fields: Mapping[str, FieldValue]) -> str:
    for key, value in fields.items():
        if not isinstance(key, str) or not (value is None or isinstance(value, (str, int, bool))):
            raise TypeError(f"field {key!r} has unsupported type {type(value).__name__}")
    return dumps(dict(fields))


def decode_fields(text: str) -> dict[str, FieldValue]:
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("fields_json is not an object")
    return data


def encode_plan(plan: PlanSnapshot | None) -> str | None:
    if plan is None:
        return None
    return dumps(
        {"source": plan.source, "captured_at": plan.captured_at, "items": list(plan.items)}
    )


def decode_plan(text: str | None) -> PlanSnapshot | None:
    if text is None:
        return None
    data = json.loads(text)
    items = tuple((str(s), str(t)) for s, t in data["items"])
    return PlanSnapshot(data["source"], data["captured_at"], items)


def _encode_test(test: TestRun | None) -> dict[str, Any] | None:
    if test is None:
        return None
    return {
        "command_digest": test.command_digest,
        "program": test.program,
        "scope": test.scope,
        "environment_summary": test.environment_summary,
        "outcome": test.outcome.value,
        "exit_code": test.exit_code,
        "observation_id": test.observation_id,
    }


def _decode_test(data: dict[str, Any] | None) -> TestRun | None:
    if data is None:
        return None
    return TestRun(
        command_digest=data["command_digest"],
        program=data["program"],
        scope=data["scope"],
        environment_summary=data["environment_summary"],
        outcome=Outcome(data["outcome"]),
        exit_code=data["exit_code"],
        observation_id=data["observation_id"],
    )


def encode_actions(actions: tuple[ActionOutcome, ...]) -> str:
    return dumps(
        [
            {
                "kind": a.kind.value,
                "target": a.target,
                "outcome": a.outcome.value,
                "test": _encode_test(a.test),
            }
            for a in actions
        ]
    )


def decode_actions(text: str) -> tuple[ActionOutcome, ...]:
    return tuple(
        ActionOutcome(
            kind=EventKind(a["kind"]),
            target=a["target"],
            outcome=Outcome(a["outcome"]),
            test=_decode_test(a["test"]),
        )
        for a in json.loads(text)
    )
