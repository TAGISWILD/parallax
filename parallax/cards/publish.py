"""Publication preview for P6 (P4 · S10; v5 §5).

``preview(store, revision, audience)`` shows exactly which fields, metadata and
evidence links would be visible to ``audience`` and which are withheld. A visible
field must not expose a withheld item by reference: anchor paths and symbols, task
goals, private conflict descriptions or other private card IDs quoted inside a
visible text block publication (``publishable=False``) until redacted.

Audiences: ``"team"`` (repository members) and ``"public"``. Field rules are P4's
proposal; P6 owns the final projection (decision D9).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from parallax.cards import conflicts
from parallax.cards.store import SqliteCardStore
from parallax.contracts.cards import CardRevision, EditorialState

Audience = Literal["team", "public"]

_VISIBLE: dict[Audience, tuple[str, ...]] = {
    "team": (
        "question",
        "conclusion",
        "state",
        "revision_no",
        "author",
        "evidence.claim",
        "evidence.procedure",
        "evidence.result",
        "evidence.environment",
        "assumptions.text",
    ),
    "public": (
        "question",
        "conclusion",
        "state",
        "revision_no",
        "evidence.claim",
        "evidence.procedure",
        "evidence.result",
    ),
}


@dataclass(frozen=True, slots=True)
class Leak:
    field: str
    kind: str  # "anchor path", "anchor symbol", "task goal", "conflict", "private card"


@dataclass(frozen=True, slots=True)
class PublicationPreview:
    revision_id: str
    audience: Audience
    visible: dict[str, object]
    withheld: tuple[str, ...]
    evidence_links: tuple[str, ...]  # evidence IDs whose summary is visible
    leaks: tuple[Leak, ...]
    publishable: bool
    blockers: tuple[str, ...]


def _secrets(store: SqliteCardStore, revision: CardRevision, repo_id: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    assumptions = [*revision.assumptions, *(a for e in revision.evidence for a in e.assumptions)]
    for assumption in assumptions:
        for anchor in assumption.anchors:
            found.append((anchor.path, "anchor path"))
            if anchor.symbol:
                found.append((anchor.symbol, "anchor symbol"))
    if revision.task_id:
        goal = store.ledger.task(revision.task_id).initial_goal
        found.append((goal, "task goal"))
    for conflict in conflicts.conflicts(store, repo_id):
        if revision.revision_id in conflict.members:
            found.append((conflict.conflict_id, "conflict"))
    for card_id in store.cards(repo_id):
        if card_id != revision.card_id:
            found.append((card_id, "private card"))
    return [(text, kind) for text, kind in found if len(text.strip()) >= 4]


def preview(
    store: SqliteCardStore, revision: CardRevision, audience: Audience
) -> PublicationPreview:
    repo_id = store.repo_of(revision.card_id)
    allowed = _VISIBLE[audience]
    visible: dict[str, object] = {}
    for name in ("question", "conclusion", "state", "revision_no", "author"):
        if name in allowed:
            value = getattr(revision, name)
            visible[name] = value.value if isinstance(value, EditorialState) else value
    links = []
    for ev in revision.evidence:
        summary = {
            k.split(".")[1]: getattr(ev, k.split(".")[1])
            for k in allowed
            if k.startswith("evidence.")
        }
        visible[f"evidence[{ev.evidence_id}]"] = {
            k: (v.value if hasattr(v, "value") else v) for k, v in summary.items()
        }
        links.append(ev.evidence_id)
    if "assumptions.text" in allowed:
        visible["assumptions"] = [a.text for a in revision.assumptions]
    withheld = [
        "anchors",
        "task_id",
        "source_observation_id",
        "issuer",
        "approvals",
        "applicability details",
        "conflict membership",
    ]
    if "author" not in allowed:
        withheld.append("author")
    if "evidence.environment" not in allowed:
        withheld.append("evidence environment")
    if "assumptions.text" not in allowed:
        withheld.append("assumptions")

    leaks: list[Leak] = []
    secrets = _secrets(store, revision, repo_id)

    def scan(field: str, value: object) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                scan(f"{field}.{k}", v)
        elif isinstance(value, list):
            for i, v in enumerate(value):
                scan(f"{field}[{i}]", v)
        elif isinstance(value, str):
            lowered = value.lower()
            for text, kind in secrets:
                if text.lower() in lowered:
                    leaks.append(Leak(field, kind))

    for name, value in visible.items():
        scan(name, value)
    blockers = []
    if revision.state is not EditorialState.CONCLUDED:
        blockers.append("only a concluded revision can be published")
    if store.is_quarantined(revision):
        blockers.append("quarantined")
    if leaks:
        blockers.append("a visible field references withheld content")
    return PublicationPreview(
        revision.revision_id,
        audience,
        visible,
        tuple(withheld),
        tuple(links),
        tuple(leaks),
        not blockers,
        tuple(blockers),
    )
