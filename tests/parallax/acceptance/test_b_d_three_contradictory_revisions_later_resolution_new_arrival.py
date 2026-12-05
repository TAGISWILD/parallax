"""v5 §11 · B/D · Three contradictory revisions, later resolution, new arrival (local half).

Required observation: preserve proposals; suppress affected automatic reuse until a
scoped resolution; reopen when warranted.
"""

from __future__ import annotations

from parallax.cards import conflicts
from parallax.cards.applicability import check_and_record
from parallax.cards.retrieve import automatic_candidates
from tests.parallax.unit.cards.conftest import Cards

QUESTION = "Which store holds user sessions?"


def _card(cards: Cards, conclusion: str) -> str:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    card_id = cards.concluded(
        QUESTION, conclusion, cards.assumption("save writes", "symbol_digest", (sym,))
    )
    check_and_record(cards.store, cards.store.latest(card_id), cards.repo.path)
    return card_id


def _auto(cards: Cards) -> list[str]:
    found = automatic_candidates(
        cards.store, cards.repo_id, "store user sessions", (), cards.repo.path, None
    )
    return [m.revision.card_id for m, _ in found]


def test_three_contradictions_resolution_and_new_arrival(cards: Cards) -> None:
    redis = _card(cards, "Redis")
    postgres = _card(cards, "Postgres")
    memory = _card(cards, "In-process memory")
    assert set(_auto(cards)) == {redis, postgres, memory}  # before detection

    [conflict] = conflicts.refresh(cards.store, cards.repo_id)
    assert len(conflict.members) == 3
    assert _auto(cards) == []  # suppressed until resolved

    chosen = cards.store.latest(redis).revision_id
    conflicts.resolve(cards.store, conflict.conflict_id, chosen, QUESTION, "lead")
    assert _auto(cards) == [redis]
    for card_id, text in ((postgres, "Postgres"), (memory, "In-process memory")):
        assert cards.store.latest(card_id).conclusion == text  # proposals preserved

    agreeing = _card(cards, "redis")  # agrees with the resolution: no reopen
    assert len(conflicts.refresh(cards.store, cards.repo_id)) == 1
    assert set(_auto(cards)) == {redis, agreeing}

    newcomer = _card(cards, "DynamoDB")  # a new contradictory arrival reopens
    found = conflicts.refresh(cards.store, cards.repo_id)
    assert len(found) == 2
    reopened = found[-1]
    assert reopened.reopens == conflict.conflict_id and not reopened.resolved
    assert cards.store.latest(newcomer).revision_id in reopened.members
    assert _auto(cards) == []  # suppressed again until the new conflict is resolved
    assert len(cards.store.revisions(postgres)) == 2  # nothing discarded
