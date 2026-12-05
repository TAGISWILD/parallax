"""Outcome-only projection: no free-form source strings, prompts, paths or pointers."""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import asdict
from typing import Any

from parallax.contracts.jobs import MAX_PAYLOAD_BYTES
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import Checkpoint, EventKind
from parallax.handoff.delivery import _excluded, _exclusions

CLASSES = frozenset({"action_categories", "results", "outcome_summaries"})
SECRET = re.compile(
    r"(?i)(?:sk-[a-z0-9_-]{16,}|-----BEGIN .*PRIVATE KEY|(?:password|token|api[_-]?key)\s*[:=]\s*\S+)"
)


def encode(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=True, sort_keys=True, separators=(",", ":"), allow_nan=False
    ).encode("utf-8")


def check_text(text: str, policy: CapturePolicy) -> None:
    if SECRET.search(text) or _excluded(text, _exclusions(policy.exclude_globs)):
        raise ValueError("content withheld by distillation policy")


def minimise(cp: Checkpoint, classes: frozenset[str], policy: CapturePolicy) -> bytes:
    if not classes or not classes <= CLASSES:
        raise ValueError("unsupported payload classes")
    eligible = []
    for action in cp.actions:
        if action.kind not in {
            EventKind.FILE_EDITED,
            EventKind.COMMAND_FINISHED,
            EventKind.TURN_FAILED,
        }:
            continue
        if action.kind == EventKind.FILE_EDITED and (
            action.target is None or not action.target.strip()
        ):
            # A narrowed capture allowlist may have removed the path. Without
            # provenance we cannot authorize even its associated count/result.
            continue
        if action.kind == EventKind.COMMAND_FINISHED and (
            action.test is None or action.test.scope is None or not action.test.scope.strip()
        ):
            # A program name cannot distinguish an ordinary command from a test
            # whose scope the capture allowlist removed (including command chains).
            continue
        # P1 replaces excluded/out-of-root dependencies with opaque tokens.
        # Their original paths cannot be rechecked: withhold the whole action,
        # including its category, count and result, rather than infer permission.
        dependencies = (action.target, action.test.scope if action.test else None)
        if any("tok:" in value for value in dependencies if value is not None):
            continue
        # Apply policy to the original block before projecting enums. Merely
        # removing a secret path would still expose its associated outcome/count.
        try:
            check_text(json.dumps(asdict(action), ensure_ascii=False), policy)
        except ValueError:
            continue
        eligible.append(action)
    data: dict[str, Any] = {
        "schema_version": 1,
        "evidence_refs": [cp.checkpoint_id],
        "coverage": cp.coverage.value,
    }
    # Enumerated categories/results only. Never stringify actions or copy fields
    # that may carry an excluded target, a transcript pointer or a secret.
    if "action_categories" in classes:
        data["action_categories"] = dict(Counter(a.kind.value for a in eligible))
    if "results" in classes:
        data["results"] = dict(Counter(a.outcome.value for a in eligible))
    if "outcome_summaries" in classes:
        data["outcome_summaries"] = [
            {
                "category": a.kind.value,
                "result": a.outcome.value,
                "test_result": a.test.outcome.value if a.test else None,
            }
            for a in eligible
        ]
    raw = encode(data)
    check_text(raw.decode(), policy)
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError("minimised payload exceeds 8 KiB")
    return raw


def response(raw: bytes, evidence_refs: set[str], policy: CapturePolicy) -> bytes:
    if len(raw) > MAX_PAYLOAD_BYTES:
        raise ValueError("response exceeds 8 KiB")
    data = json.loads(raw)
    if not isinstance(data, dict) or set(data) != {
        "question",
        "proposed_conclusion",
        "rejected_options",
        "evidence_refs",
    }:
        raise ValueError("invalid draft response fields")
    for field in ("question", "proposed_conclusion"):
        if not isinstance(data[field], str) or not data[field].strip():
            raise ValueError("draft text must be nonempty")
    for field in ("rejected_options", "evidence_refs"):
        if not isinstance(data[field], list) or not all(isinstance(v, str) for v in data[field]):
            raise ValueError("draft lists must contain strings")
    if not set(data["evidence_refs"]) <= evidence_refs:
        raise ValueError("draft references evidence outside the admitted source")
    check_text(json.dumps(data, ensure_ascii=False), policy)
    clean = encode(data)
    if len(clean) > MAX_PAYLOAD_BYTES:
        raise ValueError("canonical draft exceeds 8 KiB")
    return clean
