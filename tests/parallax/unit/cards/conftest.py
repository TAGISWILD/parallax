from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from parallax.capture import identity
from parallax.cards.anchors import make_anchor
from parallax.cards.store import SqliteCardStore
from parallax.contracts import ids
from parallax.contracts.cards import Anchor, Assumption, AssumptionRole, CardSource, Evidence
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import Outcome, WorktreeObservation
from parallax.observe.worktree import observe_worktree
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.gitrepo import GitRepo

SESSION_PY = """\
class SessionStore:
    def save(self, key, value):
        return redis.set(key, value)

    def load(self, key):
        return redis.get(key)


def helper():
    return 1
"""
DEPLOY_TOML = '[redis]\nreplicas = 2\nhost = "cache.internal"\n'


@dataclass
class Cards:
    repo: GitRepo
    ledger: SqliteLedgerStore
    store: SqliteCardStore
    repo_id: str
    worktree_id: str

    def observe(self) -> WorktreeObservation:
        obs = observe_worktree(
            self.ledger.worktree(self.worktree_id), CapturePolicy(), 10_000, token_key=b"k" * 32
        )
        self.ledger.save_observation(obs)
        return obs

    def anchor(
        self, rel: str, verification: str, symbol: str | None = None, **kw: object
    ) -> Anchor:
        obs = self.observe()
        return make_anchor(
            self.repo.path,
            self.repo_id,
            rel,
            verification,
            obs.observation_id,
            symbol=symbol,
            **kw,  # type: ignore[arg-type]
        )

    def assumption(
        self,
        text: str,
        verification: str | None,
        anchors: tuple[Anchor, ...] = (),
        role: AssumptionRole = AssumptionRole.REQUIRED,
        expires_at: str | None = None,
    ) -> Assumption:
        return Assumption(text, role, anchors, verification, expires_at)

    def evidence(self, claim: str = "sessions survive failover", **kw: object) -> Evidence:
        values: dict[str, object] = {
            "evidence_id": ids.new_id(),
            "claim": claim,
            "source_revision": self.repo.git("rev-parse", "HEAD"),
            "procedure": "two-replica session test",
            "result": Outcome.OK,
            "issuer": "ci",
            "environment": "replicas=2; backend=redis",
            "assumptions": (),
            "expires_at": None,
        }
        values.update(kw)
        return Evidence(**values)  # type: ignore[arg-type]

    def concluded(self, question: str, conclusion: str, *assumptions: Assumption) -> str:
        rev = self.store.create(self.repo_id, question, "dev", CardSource.EXPLICIT, None)
        rev = self.store.revise(
            rev.card_id,
            1,
            conclusion=conclusion,
            state="concluded",
            assumptions=assumptions,
            evidence=(self.evidence(),),
        )
        return rev.card_id


@pytest.fixture
def cards(git_repo: GitRepo, tmp_path: Path) -> Iterator[Cards]:
    git_repo.write("app/session.py", SESSION_PY)
    git_repo.write("deploy/redis.toml", DEPLOY_TOML)
    git_repo.commit_all("session store")
    ledger = SqliteLedgerStore(tmp_path / "store")
    reg = identity.register(git_repo.path, ledger)
    yield Cards(
        git_repo, ledger, SqliteCardStore(ledger), reg.repo.repo_id, reg.worktree.worktree_id
    )
    ledger.close()
