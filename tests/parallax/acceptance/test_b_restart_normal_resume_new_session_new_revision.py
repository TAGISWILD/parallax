"""v5 §11 · B · Restart, normal resume, new session, new revision.

Required observation: attempt spending survives restarts; revisions do not evade the
budget; correction notices can use their reserved allowance.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from parallax import hook
from parallax.capture import identity
from parallax.cards import budget
from parallax.cards.anchors import make_anchor
from parallax.cards.applicability import check_and_record
from parallax.cards.render import FRAME_OPEN
from parallax.cards.store import SqliteCardStore
from parallax.contracts.cards import Assumption, AssumptionRole, CardSource
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import AttemptReason
from parallax.observe.worktree import observe_worktree
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.acceptance.conftest import Capture

SESSION_PY = "class SessionStore:\n    def save(self, k, v):\n        return redis.set(k, v)\n"


def _add_cards(capture: Capture, count: int) -> list[str]:
    capture.repo.write("app/session.py", SESSION_PY)
    capture.repo.commit_all("session store")
    with capture.store() as ledger:
        reg = identity.resolve(capture.repo.path, ledger)
        assert reg is not None
        obs = observe_worktree(reg.worktree, CapturePolicy(), 10_000, token_key=b"k" * 32)
        ledger.save_observation(obs)
        cards = SqliteCardStore(ledger)
        anchor = make_anchor(
            capture.repo.path,
            reg.repo.repo_id,
            "app/session.py",
            "symbol_digest",
            obs.observation_id,
            symbol="SessionStore.save",
        )
        ids = []
        for n in range(count):
            rev = cards.create(
                reg.repo.repo_id,
                f"redis session failover fact {n}",
                "dev",
                CardSource.EXPLICIT,
                None,
            )
            rev = cards.revise(
                rev.card_id,
                1,
                conclusion=f"fact {n} holds",
                state="concluded",
                assumptions=(
                    Assumption(
                        "save writes to redis",
                        AssumptionRole.REQUIRED,
                        (anchor,),
                        "symbol_digest",
                        None,
                    ),
                ),
            )
            check_and_record(cards, rev, capture.repo.path)
            ids.append(rev.card_id)
    return ids


def _prompt(capture: Capture, session: str) -> str | None:
    payload = capture.payload("UserPromptSubmit", session=session, prompt="redis session failover")
    output: list[str] = []
    assert hook.run_hook(
        "UserPromptSubmit",
        payload,
        budget_ms=30_000,
        output=output,
        background=False,
        policy=CapturePolicy(),
    )
    return output[0] if output else None


def _attempt(capture: Capture) -> str:
    with capture.store() as ledger:
        return ledger.attempts(capture.task_id)[-1].attempt_id


def _spent(capture: Capture, attempt_id: str) -> Any:
    with capture.store() as ledger:
        return budget.spending(ledger, attempt_id)


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_CARDS", "1")


def test_budget_survives_restart_resume_and_new_revisions(capture: Capture, enabled: None) -> None:
    cards = _add_cards(capture, 5)
    first = _prompt(capture, "s-1")
    assert first is not None and FRAME_OPEN in first
    attempt = _attempt(capture)
    assert _spent(capture, attempt).entries == 3  # at most three per attempt

    # Restart: a fresh process/store sees the same spending; nothing more is delivered.
    assert _prompt(capture, "s-1") is None
    # Normal resume in a new agent session keeps the attempt and its budget.
    assert _prompt(capture, "s-2-resumed") is None
    assert _spent(capture, attempt).entries == 3

    # A new revision of an undelivered card does not reset the budget.
    with capture.store() as ledger:
        store = SqliteCardStore(ledger)
        rev = store.latest(cards[4])
        store.revise(cards[4], rev.revision_no, conclusion="fact 4 holds, revised")
    assert _prompt(capture, "s-2-resumed") is None
    assert _spent(capture, attempt).entries == 3

    # Only an explicit new attempt starts a new budget, and it is recorded.
    with capture.store() as ledger:
        retry = ledger.new_attempt(capture.task_id, AttemptReason.EXPLICIT_NEW)
        assert [a.reason for a in ledger.attempts(capture.task_id)][
            -1
        ] is AttemptReason.EXPLICIT_NEW
    assert _prompt(capture, "s-3-new-attempt") is not None
    assert _spent(capture, retry.attempt_id).entries >= 1
    assert _spent(capture, attempt).entries == 3


def test_correction_notice_uses_reserved_allowance(capture: Capture, enabled: None) -> None:
    cards = _add_cards(capture, 3)
    _prompt(capture, "s-1")
    attempt = _attempt(capture)
    assert _spent(capture, attempt).entries_left == 0
    with capture.store() as ledger:
        store = SqliteCardStore(ledger)
        rev = store.latest(cards[0])
        store.revise(cards[0], rev.revision_no, state="withdrawn")
    notice = _prompt(capture, "s-1")
    assert notice is not None and "withdrawn" in notice
    spent = _spent(capture, attempt)
    assert spent.control_used > 0 and spent.entries == 3  # paid from the control budget


def test_cards_flag_off_delivers_nothing(capture: Capture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    _add_cards(capture, 1)
    assert _prompt(capture, "s-1") is None


def test_ledger_root(capture: Capture) -> None:
    with SqliteLedgerStore(capture.root) as ledger:
        assert isinstance(ledger.root, Path)
