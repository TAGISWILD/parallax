"""Evidence sufficiency (P4 · S02; v5 §6).

An evidence record supports one claim under one environment. Whether it is
*sufficient* depends on what the claim requires. Requirements are explicit facets of
the target environment (``replicas>=2``, ``backend=redis``); the evidence's
``environment`` must state matching facets as ``key=value`` pairs separated by ``;``
or ``,``. Example: a cross-replica session claim needs ``replicas>=2`` and
``backend=redis``; a single-process login test (``replicas=1``) is insufficient, and
an unchanged source digest says nothing about deployment settings.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass

from parallax.contracts import clock
from parallax.contracts.cards import Evidence
from parallax.contracts.records import Outcome

_PREDICATE = re.compile(r"^(>=|<=|>|<|==|!=)?\s*(.+)$")


def environment_facets(environment: str) -> dict[str, str]:
    facets: dict[str, str] = {}
    for part in re.split(r"[;,]", environment):
        key, sep, value = part.partition("=")
        if sep and key.strip():
            facets[key.strip().lower()] = value.strip()
    return facets


def _satisfies(value: str, predicate: str) -> bool:
    match = _PREDICATE.match(predicate.strip())
    if match is None:
        return False
    op, expected = match.group(1) or "==", match.group(2).strip()
    try:
        a, b = float(value), float(expected)
    except ValueError:
        if op == "==":
            return value.lower() == expected.lower()
        if op == "!=":
            return value.lower() != expected.lower()
        return False
    return {
        ">=": a >= b,
        "<=": a <= b,
        ">": a > b,
        "<": a < b,
        "==": a == b,
        "!=": a != b,
    }[op]


@dataclass(frozen=True, slots=True)
class Assessment:
    sufficient: bool
    problems: tuple[str, ...]


def assess(
    evidence: Evidence,
    requires: Mapping[str, str],
    *,
    now: str | None = None,
) -> Assessment:
    """Is ``evidence`` sufficient for a claim that ``requires`` these environment facets?"""
    problems: list[str] = []
    if evidence.result is not Outcome.OK:
        problems.append(f"result is {evidence.result.value}")
    if not evidence.procedure.strip():
        problems.append("no procedure recorded")
    if evidence.expires_at is not None and evidence.expires_at <= (now or clock.now()):
        problems.append("expired")
    facets = environment_facets(evidence.environment)
    for key, predicate in requires.items():
        value = facets.get(key.lower())
        if value is None:
            problems.append(f"environment does not state {key}")
        elif not _satisfies(value, predicate):
            problems.append(f"{key}={value} does not satisfy {predicate}")
    return Assessment(not problems, tuple(problems))
