"""v5 §11 · B · Unrelated merge, squash, revert, external config drift.

Required observation: delivery and applicability evolve independently; unchanged
symbols do not approve a conclusion.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

from parallax.capture import identity
from parallax.cards.anchors import make_anchor
from parallax.cards.applicability import check, check_and_record
from parallax.cards.retrieve import automatic_candidates
from parallax.cards.store import SqliteCardStore
from parallax.contracts import ids
from parallax.contracts.cards import (
    Applicability,
    Assumption,
    AssumptionRole,
    CardRevision,
    CardSource,
    Evidence,
)
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import Outcome
from parallax.observe.worktree import observe_worktree
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.gitrepo import GitRepo

SESSION_PY = "class SessionStore:\n    def save(self, k, v):\n        return redis.set(k, v)\n"


@dataclass
class World:
    repo: GitRepo
    store: SqliteCardStore
    repo_id: str
    obs_id: str

    def card(self, *assumptions: Assumption, source_revision: str | None = None) -> CardRevision:
        rev = self.store.create(
            self.repo_id, "Do sessions survive failover?", "dev", CardSource.EXPLICIT, None
        )
        evidence = Evidence(
            ids.new_id(),
            "sessions survive failover",
            source_revision or self.repo.git("rev-parse", "HEAD"),
            "two-replica session test",
            Outcome.OK,
            "ci",
            "replicas=2; backend=redis",
            (),
            None,
        )
        return self.store.revise(
            rev.card_id,
            1,
            conclusion="yes",
            state="concluded",
            assumptions=assumptions,
            evidence=(evidence,),
        )

    def assumption(self, rel: str, method: str, symbol: str | None) -> Assumption:
        anchor = make_anchor(self.repo.path, self.repo_id, rel, method, self.obs_id, symbol=symbol)
        return Assumption(f"{rel} {symbol}", AssumptionRole.REQUIRED, (anchor,), method, None)

    def result(self, rev: CardRevision) -> Applicability:
        return check(rev, self.repo.path).result


@pytest.fixture
def world(git_repo: GitRepo, tmp_path: Path) -> Iterator[World]:
    git_repo.write("app/session.py", SESSION_PY)
    git_repo.write("deploy/redis.toml", "[redis]\nreplicas = 2\n")
    git_repo.commit_all("sessions in redis")
    ledger = SqliteLedgerStore(tmp_path / "store")
    reg = identity.register(git_repo.path, ledger)
    obs = observe_worktree(reg.worktree, CapturePolicy(), 10_000, token_key=b"k" * 32)
    ledger.save_observation(obs)
    yield World(git_repo, SqliteCardStore(ledger), reg.repo.repo_id, obs.observation_id)
    ledger.close()


def test_unrelated_merge_keeps_applicability_but_approves_nothing(world: World) -> None:
    rev = world.card(world.assumption("app/session.py", "symbol_digest", "SessionStore.save"))
    world.repo.git("checkout", "-q", "-b", "feature")
    world.repo.write("docs/readme.md", "unrelated\n")
    world.repo.commit_all("unrelated work")
    world.repo.git("checkout", "-q", "main")
    world.repo.git("merge", "-q", "--no-ff", "feature", "-m", "merge feature")
    assert world.result(rev) is Applicability.CHECKED
    assert world.store.approvals(rev.revision_id) == []  # a merge is not an approval
    draft = world.store.create(
        world.repo_id, "Unchanged symbol draft", "dev", CardSource.EXPLICIT, None
    )
    found = automatic_candidates(
        world.store, world.repo_id, "unchanged symbol draft", (), world.repo.path, None
    )
    assert draft.card_id not in [m.revision.card_id for m, _ in found]


def test_squash_merge_needs_renewed_checks(world: World) -> None:
    world.repo.git("checkout", "-q", "-b", "work")
    world.repo.write("app/extra.py", "X = 1\n")
    branch_commit = world.repo.commit_all("branch commit")
    world.repo.git("checkout", "-q", "main")
    world.repo.git("merge", "-q", "--squash", "work")
    world.repo.git("commit", "-q", "-m", "squashed")
    world.repo.git("branch", "-q", "-D", "work")
    rev = world.card(
        world.assumption("app/session.py", "symbol_digest", "SessionStore.save"),
        source_revision=branch_commit,
    )
    report = check(rev, world.repo.path)
    assert report.result is Applicability.CHECKED  # destination content re-verified
    assert any("not in this history" in text for text in report.limitations)


def test_revert_removes_automatic_eligibility(world: World) -> None:
    world.repo.write(
        "app/session.py", SESSION_PY.replace("redis.set(k, v)", "redis.set(k, v, ex=60)")
    )
    change = world.repo.commit_all("add expiry")
    rev = world.card(world.assumption("app/session.py", "symbol_digest", "SessionStore.save"))
    report, _ = check_and_record(world.store, rev, world.repo.path)
    assert report.result is Applicability.CHECKED
    world.repo.git("revert", "--no-edit", change)
    assert world.result(rev) is Applicability.CHANGED
    found = automatic_candidates(
        world.store, world.repo_id, "sessions failover", (), world.repo.path, None
    )
    assert found == []


def test_external_config_drift(world: World) -> None:
    rev = world.card(world.assumption("deploy/redis.toml", "config_key", "redis.replicas"))
    assert world.result(rev) is Applicability.CHECKED
    (world.repo.path / "deploy/redis.toml").write_text("[redis]\nreplicas = 1\n")
    assert world.result(rev) is Applicability.CHANGED
    outside = Assumption("production runs 2 replicas", AssumptionRole.REQUIRED, (), "manual", None)
    rev2 = world.card(outside)
    assert world.result(rev2) is Applicability.UNKNOWN  # outside the repo: deliberate only
