"""v5 §11 · B/D · Required configuration unreadable, changed or expired.

Required observation: zero automatic index entries and full cards on the prompt and
mid-session paths; authorised deliberate lookup explains the limitation.
"""

from __future__ import annotations

from collections.abc import Callable

import pytest

from parallax.adapters.claude_code import MANIFEST_V2
from parallax.cards.applicability import check_and_record
from parallax.cards.delivery import deliver
from parallax.cards.retrieve import lookup
from parallax.contracts.cards import Applicability
from tests.parallax.unit.cards.conftest import Cards


def _break_unreadable(cards: Cards) -> None:
    (cards.repo.path / "deploy/redis.toml").write_text("[redis\nreplicas = ")


def _break_changed(cards: Cards) -> None:
    (cards.repo.path / "deploy/redis.toml").write_text("[redis]\nreplicas = 1\n")


@pytest.mark.parametrize(
    ("case", "breaker", "expected"),
    [
        ("unreadable", _break_unreadable, Applicability.UNKNOWN),
        ("changed", _break_changed, Applicability.CHANGED),
        ("expired", None, Applicability.UNKNOWN),
    ],
)
def test_required_configuration_blocks_every_automatic_path(
    cards: Cards, case: str, breaker: Callable[[Cards], None] | None, expected: Applicability
) -> None:
    cfg = cards.anchor("deploy/redis.toml", "config_key", "redis.replicas")
    expires = "2000-01-01T00:00:00.000Z" if case == "expired" else None
    card_id = cards.concluded(
        "Is redis configured with two replicas for failover?",
        "Yes",
        cards.assumption("redis runs two replicas", "config_key", (cfg,), expires_at=expires),
    )
    if breaker is not None:
        breaker(cards)
    _task, attempt = cards.ledger.start_task(cards.repo_id, "failover work")
    for hook_name in ("UserPromptSubmit", "SessionStart"):  # prompt and mid-session paths
        result = deliver(
            cards.store,
            repo_id=cards.repo_id,
            attempt_id=attempt.attempt_id,
            destination=f"claude_code:{hook_name}",
            hook_name=hook_name,
            manifest=MANIFEST_V2,
            cards_enabled=True,
            query="redis replicas failover",
            paths=("deploy/redis.toml",),
            root=cards.repo.path,
        )
        assert result.text is None and result.entries == ()
    record = cards.store.applicability(cards.store.latest(card_id).revision_id)
    assert record is not None and record.result is expected

    [match] = lookup(cards.store, cards.repo_id, "redis replicas failover")
    assert not match.eligible
    assert f"applicability {expected.value}" in match.reasons


def test_check_records_the_reason(cards: Cards) -> None:
    cfg = cards.anchor("deploy/redis.toml", "config_key", "redis.replicas")
    card_id = cards.concluded("q", "a", cards.assumption("two replicas", "config_key", (cfg,)))
    _break_unreadable(cards)
    report, record = check_and_record(cards.store, cards.store.latest(card_id), cards.repo.path)
    assert report.items[0]["reason"] == "anchor target is unreadable"
    assert record.details[0]["reason"] == "anchor target is unreadable"
