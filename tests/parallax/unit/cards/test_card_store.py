"""P4 · S01/S02: card store, revisions, evidence and anchors."""

from __future__ import annotations

import dataclasses
import sqlite3

import pytest

from parallax.cards.anchors import config_probe, file_probe, make_anchor, symbol_probe
from parallax.cards.evidence import assess, environment_facets
from parallax.cards.store import SqliteCardStore
from parallax.contracts import ids
from parallax.contracts.cards import (
    Applicability,
    AssumptionRole,
    CardSource,
    EditorialState,
    RevisionConflictError,
)
from parallax.contracts.records import Outcome
from parallax.contracts.store import InvalidRecordError, NotFoundError
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.unit.cards.conftest import Cards

# ------------------------------------------------------------------- revisions


def test_create_is_a_draft_revision_one(cards: Cards) -> None:
    rev = cards.store.create(
        cards.repo_id, "Do sessions survive failover?", "dev", CardSource.EXPLICIT, None
    )
    assert (rev.revision_no, rev.state, rev.conclusion, rev.supersedes) == (
        1,
        EditorialState.DRAFT,
        None,
        None,
    )
    assert cards.store.latest(rev.card_id) == rev == cards.store.revision(rev.revision_id)
    assert cards.store.cards(cards.repo_id) == [rev.card_id]


def test_create_needs_known_repo_and_question(cards: Cards) -> None:
    with pytest.raises(NotFoundError):
        cards.store.create(ids.new_id(), "q", "dev", CardSource.EXPLICIT, None)
    with pytest.raises(InvalidRecordError):
        cards.store.create(cards.repo_id, "  ", "dev", CardSource.EXPLICIT, None)


def test_every_change_is_a_new_immutable_revision(cards: Cards) -> None:
    first = cards.store.create(cards.repo_id, "q", "dev", CardSource.EXPLICIT, None)
    second = cards.store.revise(first.card_id, 1, conclusion="yes", state="concluded")
    third = cards.store.revise(first.card_id, 2, evidence=(cards.evidence(),))
    assert [r.revision_no for r in cards.store.revisions(first.card_id)] == [1, 2, 3]
    assert (second.supersedes, third.supersedes) == (first.revision_id, second.revision_id)
    assert third.conclusion == "yes" and third.state is EditorialState.CONCLUDED  # carried
    assert cards.store.revision(first.revision_id) == first  # history intact
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        cards.ledger.conn.execute("UPDATE card_revision SET conclusion = 'no'")


def test_stale_revise_keeps_the_proposal_and_writes_nothing(cards: Cards) -> None:
    rev = cards.store.create(cards.repo_id, "q", "dev", CardSource.EXPLICIT, None)
    cards.store.revise(rev.card_id, 1, conclusion="A")
    with pytest.raises(RevisionConflictError) as err:
        cards.store.revise(rev.card_id, 1, conclusion="B", state="concluded")
    assert err.value.proposal == {"conclusion": "B", "state": "concluded"}
    assert err.value.current.revision_no == 2 and err.value.current.conclusion == "A"
    assert len(cards.store.revisions(rev.card_id)) == 2


def test_revision_rules(cards: Cards) -> None:
    rev = cards.store.create(cards.repo_id, "q", "dev", CardSource.EXPLICIT, None)
    with pytest.raises(InvalidRecordError, match="needs a conclusion"):
        cards.store.revise(rev.card_id, 1, state="concluded")
    with pytest.raises(InvalidRecordError, match="changes nothing"):
        cards.store.revise(rev.card_id, 1, question="q")
    with pytest.raises(InvalidRecordError, match="cannot revise"):
        cards.store.revise(rev.card_id, 1, revision_no=9)
    with pytest.raises(InvalidRecordError, match="must change"):
        cards.store.revise(rev.card_id, 1)


def test_distilled_revisions_cannot_conclude(cards: Cards) -> None:
    rev = cards.store.create(cards.repo_id, "q", "p5", CardSource.DISTILLED, None)
    with pytest.raises(InvalidRecordError, match="stay drafts"):
        cards.store.revise(rev.card_id, 1, conclusion="x", state="concluded")
    human = cards.store.revise(
        rev.card_id, 1, conclusion="x", state="concluded", source="human", author="dev"
    )
    assert human.state is EditorialState.CONCLUDED


def test_approval_and_applicability_never_carry_over(cards: Cards) -> None:
    card_id = cards.concluded("q", "yes")
    first = cards.store.latest(card_id)
    cards.store.approve(first.revision_id, "lead")
    cards.store.record_applicability(first.revision_id, None, Applicability.CHECKED, [])
    second = cards.store.revise(card_id, first.revision_no, conclusion="yes, with sticky sessions")
    assert cards.store.approvals(first.revision_id) == ["lead"]
    assert cards.store.approvals(second.revision_id) == []
    assert cards.store.applicability(second.revision_id) is None
    with pytest.raises(InvalidRecordError):
        cards.store.approve(
            cards.store.create(cards.repo_id, "d", "dev", CardSource.EXPLICIT, None).revision_id,
            "lead",
        )


def test_full_round_trip_with_evidence_assumptions_anchors(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    cfg = cards.anchor("deploy/redis.toml", "config_key", "redis.replicas")
    ev = cards.evidence(
        assumptions=(cards.assumption("target runs 2 replicas", "config_key", (cfg,)),)
    )
    rev = cards.store.create(cards.repo_id, "q", "dev", CardSource.EXPLICIT, None)
    stored = cards.store.revise(
        rev.card_id,
        1,
        conclusion="Sessions survive failover",
        state="concluded",
        evidence=(ev,),
        assumptions=(cards.assumption("save() writes to redis", "symbol_digest", (sym,)),),
    )
    again = SqliteCardStore(cards.ledger).revision(stored.revision_id)
    assert again == stored
    assert again.assumptions[0].anchors[0].symbol == "SessionStore.save"
    assert again.evidence[0].assumptions[0].anchors[0].verification == "config_key"


def test_anchor_must_belong_to_card_repo(cards: Cards) -> None:
    other = cards.ledger.register_repo("/other/.git", "other")
    sym = cards.anchor("app/session.py", "file_digest")
    foreign = dataclasses.replace(sym, repo_id=other.repo_id)
    rev = cards.store.create(cards.repo_id, "q", "dev", CardSource.EXPLICIT, None)
    with pytest.raises(InvalidRecordError, match="repository"):
        cards.store.revise(
            rev.card_id, 1, assumptions=(cards.assumption("x", "file_digest", (foreign,)),)
        )


def test_quarantine(cards: Cards) -> None:
    card_id = cards.concluded("q", "yes")
    rev = cards.store.latest(card_id)
    assert not cards.store.is_quarantined(rev)
    qid = cards.store.quarantine(card_id, "reported as wrong")
    assert cards.store.is_quarantined(rev)
    cards.store.lift_quarantine(qid)
    assert not cards.store.is_quarantined(rev)
    with pytest.raises(NotFoundError):
        cards.store.lift_quarantine(qid)


def test_card_store_needs_v3(tmp_path: object) -> None:
    class Old:
        contract_version = 2

    with pytest.raises(InvalidRecordError):
        SqliteCardStore(Old())  # type: ignore[arg-type]


def test_ledger_store_is_shared(cards: Cards) -> None:
    assert isinstance(cards.store.ledger, SqliteLedgerStore)


# -------------------------------------------------------------------- evidence


def test_single_process_test_is_insufficient_for_cross_replica_claim(cards: Cards) -> None:
    requires = {"replicas": ">=2", "backend": "redis"}
    login_test = cards.evidence(procedure="login test", environment="replicas=1; process=single")
    weak = assess(login_test, requires)
    assert not weak.sufficient
    assert "replicas=1 does not satisfy >=2" in weak.problems
    assert "environment does not state backend" in weak.problems
    strong = cards.evidence(
        procedure="two-replica session test", environment="replicas=2, backend=redis"
    )
    assert assess(strong, requires).sufficient


def test_evidence_result_and_expiry_count(cards: Cards) -> None:
    failed = cards.evidence(result=Outcome.FAILED)
    assert "result is failed" in assess(failed, {}).problems
    expired = cards.evidence(expires_at="2000-01-01T00:00:00.000Z")
    assert "expired" in assess(expired, {}).problems


def test_environment_facets() -> None:
    assert environment_facets("Replicas=2; backend = redis, junk") == {
        "replicas": "2",
        "backend": "redis",
    }


# --------------------------------------------------------------------- anchors


def test_probes(cards: Cards) -> None:
    root = cards.repo.path
    assert file_probe(root, "app/session.py").status == "ok"
    assert file_probe(root, "nope.py").status == "missing"
    assert file_probe(root, "../escape").status == "unsupported"
    assert symbol_probe(root, "app/session.py", "SessionStore.save").status == "ok"
    assert symbol_probe(root, "app/session.py", "SessionStore.nope").status == "missing"
    assert symbol_probe(root, "deploy/redis.toml", "x").status == "unsupported"
    assert config_probe(root, "deploy/redis.toml", "redis.replicas").status == "ok"
    assert config_probe(root, "deploy/redis.toml", "redis.port").status == "missing"
    cards.repo.write("dup.py", "def f():\n    pass\n\ndef f():\n    pass\n")
    assert symbol_probe(root, "dup.py", "f").status == "ambiguous"
    cards.repo.write("broken.toml", "[x")
    assert config_probe(root, "broken.toml", "x").status == "unreadable"


def test_symbol_digest_ignores_unrelated_edits(cards: Cards) -> None:
    root = cards.repo.path
    before = symbol_probe(root, "app/session.py", "SessionStore.save").digest
    cards.repo.write("app/session.py", "# a new comment\n" + (root / "app/session.py").read_text())
    assert symbol_probe(root, "app/session.py", "SessionStore.save").digest == before
    assert file_probe(root, "app/session.py").digest != before


def test_make_anchor_refuses_what_it_cannot_digest(cards: Cards) -> None:
    obs = cards.observe()
    with pytest.raises(ValueError, match="missing"):
        make_anchor(cards.repo.path, cards.repo_id, "gone.py", "file_digest", obs.observation_id)
    with pytest.raises(ValueError, match="unknown verification"):
        make_anchor(cards.repo.path, cards.repo_id, "app/session.py", "vibes", obs.observation_id)
    manual = make_anchor(
        cards.repo.path, cards.repo_id, "ops/runbook", "manual", obs.observation_id
    )
    assert manual.digest == "manual" and manual.role is AssumptionRole.REQUIRED


def test_symbol_digest_ignores_line_endings(cards: Cards) -> None:
    root = cards.repo.path
    before = symbol_probe(root, "app/session.py", "SessionStore.save").digest
    path = root / "app/session.py"
    path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    assert symbol_probe(root, "app/session.py", "SessionStore.save").digest == before
    assert file_probe(root, "app/session.py").digest != before
