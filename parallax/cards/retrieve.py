"""Retrieval (P4 · S05/S06; v5 §6).

* Candidates come from anchor overlap with the current context (paths) and lexical
  matches (FTS5 BM25). Broadly anchored paths are discounted by anchor frequency.
* **Eligibility is filtered before ranking** for automatic delivery: concluded,
  current applicability ``CHECKED`` (re-checked now, not remembered), not quarantined,
  not withdrawn, no unresolved or contradicting conflict. Unknown dependency scope is
  deliberate-lookup-only.
* Deliberate lookup returns eligible and ineligible matches alike, each with the
  reasons it would not be delivered automatically. Quarantined cards are suppressed
  from ordinary lookup too.
* No embeddings (vectors are a P5 ablation).
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from parallax.cards import conflicts
from parallax.cards.applicability import ApplicabilityReport, check_and_record
from parallax.cards.store import ApplicabilityRecord, SqliteCardStore
from parallax.contracts.cards import Applicability, CardRevision, EditorialState
from parallax.contracts.records import WorktreeObservation

CANDIDATE_LIMIT = 50
_WORD = re.compile(r"[A-Za-z0-9_]{3,}")
_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "this",
        "that",
        "from",
        "are",
        "was",
        "but",
        "not",
        "you",
        "can",
        "how",
        "why",
        "what",
        "when",
        "should",
        "does",
        "into",
        "have",
        "has",
    }
)


def terms_of(text: str) -> list[str]:
    seen: dict[str, None] = {}
    for word in _WORD.findall(text.lower()):
        if word not in _STOP:
            seen[word] = None
    return list(seen)[:32]


@dataclass(frozen=True, slots=True)
class Match:
    revision: CardRevision
    score: float
    eligible: bool
    reasons: tuple[str, ...]  # why it is not eligible for automatic delivery
    applicability: Applicability | None
    checked_at: str | None
    limitations: tuple[str, ...]


def static_reasons(store: SqliteCardStore, revision: CardRevision, repo_id: str) -> list[str]:
    """Eligibility conditions that need no worktree check."""
    reasons = []
    if revision.state is EditorialState.WITHDRAWN:
        reasons.append("withdrawn")
    elif revision.state is not EditorialState.CONCLUDED:
        reasons.append("not concluded")
    if store.is_quarantined(revision):
        reasons.append("quarantined")
    blocked = conflicts.blocking_reason(store, revision, repo_id)
    if blocked:
        reasons.append(blocked)
    return reasons


def _scores(
    store: SqliteCardStore,
    repo_id: str,
    paths: Sequence[str],
    terms: Sequence[str],
    *,
    lexical_eligible: Callable[[str], bool] | None = None,
) -> dict[str, float]:
    scores: dict[str, float] = {}
    index = store.anchor_paths(repo_id)
    total_cards = max(len(store.cards(repo_id)), 1)
    for path in dict.fromkeys(paths):
        holders = index.get(path, set())
        if not holders:
            continue
        weight = 1.0 / math.log2(2 + len(holders)) * (1.0 if len(holders) < total_cards else 0.5)
        for card_id in holders:
            scores[card_id] = scores.get(card_id, 0.0) + 2.0 * weight
    accepted = 0
    offset = 0
    while True:
        page = store.text_matches(repo_id, terms, CANDIDATE_LIMIT, offset=offset)
        for revision_id, bm25 in page:
            card_id = store.revision(revision_id).card_id
            if lexical_eligible is not None and not lexical_eligible(card_id):
                continue
            scores[card_id] = scores.get(card_id, 0.0) + 1.0 / (1.0 + math.exp(bm25))
            accepted += 1
            if accepted == CANDIDATE_LIMIT:
                return scores
        if len(page) < CANDIDATE_LIMIT:
            return scores
        offset += len(page)


def lookup(
    store: SqliteCardStore,
    repo_id: str,
    query: str,
    paths: Sequence[str] = (),
    *,
    limit: int = 10,
) -> list[Match]:
    """Deliberate lookup: every match with its eligibility explained. Uses recorded
    applicability (no worktree read); quarantined cards are left out entirely."""
    out = []
    for card_id, score in _scores(store, repo_id, paths, terms_of(query)).items():
        revision = store.latest(card_id)
        if store.is_quarantined(revision):
            continue
        reasons = static_reasons(store, revision, repo_id)
        record = store.applicability(revision.revision_id)
        limitations: tuple[str, ...] = ()
        if record is None:
            reasons.append("applicability never checked")
        else:
            limitations = tuple(str(d["limitation"]) for d in record.details if "limitation" in d)
            if record.result is not Applicability.CHECKED:
                reasons.append(f"applicability {record.result.value}")
        out.append(
            Match(
                revision,
                score,
                not reasons,
                tuple(reasons),
                record.result if record else None,
                record.checked_at if record else None,
                limitations,
            )
        )
    out.sort(key=lambda m: (-m.score, m.revision.card_id))
    return out[:limit]


def automatic_candidates(
    store: SqliteCardStore,
    repo_id: str,
    query: str,
    paths: Sequence[str],
    root: Path,
    observation: WorktreeObservation | None,
) -> list[tuple[Match, ApplicabilityReport]]:
    """Eligible matches only, filtered *before* ranking, with a fresh recorded check."""

    @cache
    def checked(
        card_id: str,
    ) -> tuple[CardRevision, ApplicabilityReport, ApplicabilityRecord] | None:
        revision = store.latest(card_id)
        if static_reasons(store, revision, repo_id):
            return None
        report, record = check_and_record(store, revision, root, observation)
        if report.result is not Applicability.CHECKED:
            return None
        return revision, report, record

    eligible = []
    scores = _scores(
        store,
        repo_id,
        paths,
        terms_of(query),
        lexical_eligible=lambda card_id: checked(card_id) is not None,
    )
    for card_id, score in scores.items():
        candidate = checked(card_id)
        if candidate is None:
            continue
        revision, report, record = candidate
        match = Match(
            revision, score, True, (), report.result, record.checked_at, report.limitations
        )
        eligible.append((match, report))
    eligible.sort(key=lambda pair: (-pair[0].score, pair[0].revision.card_id))
    return eligible
