"""P4 · S03 applicability and S04 PRISM decision import."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from parallax.cards.anchors import probe
from parallax.cards.applicability import check, check_and_record
from parallax.cards.prism_import import import_decisions, read_decisions
from parallax.contracts.cards import Applicability, AssumptionRole, EditorialState
from parallax.contracts.records import FsStability
from tests.parallax.unit.cards.conftest import Cards


def _card(cards: Cards, *assumptions: object) -> object:
    return cards.store.latest(cards.concluded("Do sessions survive failover?", "yes", *assumptions))  # type: ignore[arg-type]


def test_all_required_verified_is_checked(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    cfg = cards.anchor("deploy/redis.toml", "config_key", "redis.replicas")
    rev = _card(
        cards,
        cards.assumption("save writes to redis", "symbol_digest", (sym,)),
        cards.assumption("two replicas configured", "config_key", (cfg,)),
    )
    report = check(rev, cards.repo.path, cards.observe())  # type: ignore[arg-type]
    assert report.result is Applicability.CHECKED
    assert [i["outcome"] for i in report.items] == ["checked", "checked"]


def test_symbol_change_is_changed_but_unrelated_edit_is_not(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    rev = _card(cards, cards.assumption("save writes to redis", "symbol_digest", (sym,)))
    path = cards.repo.path / "app/session.py"
    path.write_text(
        path.read_text().replace("def helper():\n    return 1", "def helper():\n    return 2")
    )
    assert check(rev, cards.repo.path).result is Applicability.CHECKED  # type: ignore[arg-type]
    path.write_text(path.read_text().replace("redis.set", "memcache.set"))
    report = check(rev, cards.repo.path)  # type: ignore[arg-type]
    assert report.result is Applicability.CHANGED
    assert report.items[0]["reason"] == "symbol_digest changed"


def test_file_level_anchor_does_not_establish_a_symbol_assumption(cards: Cards) -> None:
    whole_file = cards.anchor("app/session.py", "file_digest")
    rev = _card(cards, cards.assumption("save writes to redis", "symbol_digest", (whole_file,)))
    report = check(rev, cards.repo.path)  # type: ignore[arg-type]
    assert report.result is Applicability.UNKNOWN
    assert "no anchor establishes it" in report.items[0]["reason"]


def test_python_symbol_digest_includes_decorators(cards: Cards) -> None:
    path = cards.repo.path / "app/session.py"
    source = path.read_text().replace(
        "    def save", "    @cache(\n        ttl=60,\n    )\n    def save"
    )
    path.write_bytes(source.encode())
    anchor = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    path.write_bytes(source.replace("\n", "\r\n").encode())
    assert probe(cards.repo.path, anchor).digest == anchor.digest
    path.write_bytes(source.replace("ttl=60", "ttl=0").encode())
    assert probe(cards.repo.path, anchor).digest != anchor.digest


def test_previous_python_symbol_digest_is_stale(cards: Cards) -> None:
    anchor = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    old_anchor = replace(anchor, parser_version="python-ast/1")
    assert probe(cards.repo.path, old_anchor).status == "stale_parser"


def test_unknowns_block(cards: Cards) -> None:
    cfg = cards.anchor("deploy/redis.toml", "config_key", "redis.replicas")
    cases = {
        "manual": cards.assumption("prod load balancer is sticky", "manual"),
        "unverifiable": cards.assumption("people agree", None),
        "expired": cards.assumption(
            "replicas", "config_key", (cfg,), expires_at="2000-01-01T00:00:00.000Z"
        ),
    }
    for name, assumption in cases.items():
        rev = _card(cards, assumption)
        assert check(rev, cards.repo.path).result is Applicability.UNKNOWN, name  # type: ignore[arg-type]


def test_no_required_assumptions_is_unknown_scope(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    rev = _card(
        cards,
        cards.assumption(
            "nice to know", "symbol_digest", (sym,), role=AssumptionRole.INFORMATIONAL
        ),
    )
    report = check(rev, cards.repo.path)  # type: ignore[arg-type]
    assert report.result is Applicability.UNKNOWN
    assert any("dependency scope is unknown" in text for text in report.limitations)


def test_informational_gaps_are_limitations_only(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    rev = _card(
        cards,
        cards.assumption("save writes to redis", "symbol_digest", (sym,)),
        cards.assumption("ops runbook is current", "manual", role=AssumptionRole.INFORMATIONAL),
    )
    report = check(rev, cards.repo.path)  # type: ignore[arg-type]
    assert report.result is Applicability.CHECKED
    assert any("informational assumption 2" in text for text in report.limitations)


def test_unstable_or_excluded_observation_is_unknown(cards: Cards) -> None:
    from dataclasses import replace

    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    rev = _card(cards, cards.assumption("save writes to redis", "symbol_digest", (sym,)))
    obs = cards.observe()
    unstable = replace(obs, stability=FsStability.UNSTABLE)
    assert check(rev, cards.repo.path, unstable).result is Applicability.UNKNOWN  # type: ignore[arg-type]


def test_missing_target_is_changed(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    rev = _card(cards, cards.assumption("save writes to redis", "symbol_digest", (sym,)))
    (cards.repo.path / "app/session.py").unlink()
    assert check(rev, cards.repo.path).result is Applicability.CHANGED  # type: ignore[arg-type]


def test_evidence_assumptions_are_checked_too(cards: Cards) -> None:
    cfg = cards.anchor("deploy/redis.toml", "config_key", "redis.replicas")
    ev = cards.evidence(assumptions=(cards.assumption("2 replicas", "config_key", (cfg,)),))
    rev = cards.store.create(
        cards.repo_id,
        "q",
        "dev",
        __import__("parallax.contracts.cards", fromlist=["CardSource"]).CardSource.EXPLICIT,
        None,
    )
    rev = cards.store.revise(rev.card_id, 1, conclusion="yes", state="concluded", evidence=(ev,))
    assert check(rev, cards.repo.path).result is Applicability.CHECKED
    (cards.repo.path / "deploy/redis.toml").write_text("[redis]\nreplicas = 1\n")
    assert check(rev, cards.repo.path).result is Applicability.CHANGED


def test_check_is_recorded_per_exact_revision(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    rev = _card(cards, cards.assumption("save writes to redis", "symbol_digest", (sym,)))
    obs = cards.observe()
    report, record = check_and_record(cards.store, rev, cards.repo.path, obs)  # type: ignore[arg-type]
    current = cards.store.applicability(rev.revision_id)  # type: ignore[attr-defined]
    assert current == record and current.result is report.result is Applicability.CHECKED
    assert current.observation_id == obs.observation_id
    assert "redis" not in str(current.details)  # reasons only, never file contents


def test_squashed_source_commit_is_a_limitation(cards: Cards) -> None:
    sym = cards.anchor("app/session.py", "symbol_digest", "SessionStore.save")
    ev = cards.evidence(source_revision="0" * 40)
    rev = cards.store.create(
        cards.repo_id,
        "q",
        "dev",
        __import__("parallax.contracts.cards", fromlist=["CardSource"]).CardSource.EXPLICIT,
        None,
    )
    rev = cards.store.revise(
        rev.card_id,
        1,
        conclusion="y",
        state="concluded",
        evidence=(ev,),
        assumptions=(cards.assumption("save", "symbol_digest", (sym,)),),
    )
    report = check(rev, cards.repo.path)
    assert report.result is Applicability.CHECKED
    dirty = cards.evidence(source_revision="sha256:abc")
    rev2 = cards.store.revise(rev.card_id, 2, evidence=(dirty,))
    assert any("uncommitted" in t for t in check(rev2, cards.repo.path).limitations)


# ---------------------------------------------------------------- S04 import


def test_prism_decisions_import_as_unknown_drafts(cards: Cards) -> None:
    folder = cards.repo.path / ".aicontext" / "decisions"
    folder.mkdir(parents=True)
    (folder / "0001-use-redis.md").write_text(
        "# 0001: Use Redis for sessions\n- status: accepted\n- date: 2026-01-01\n\n## Decision\nSessions in Redis.\n"
    )
    (folder / "0002-empty.md").write_text("")
    before = sorted(p.name for p in folder.iterdir())
    assert [d.title for d in read_decisions(cards.repo.path)] == ["Use Redis for sessions"]
    created = import_decisions(cards.store, cards.repo_id, cards.repo.path, "dev")
    assert len(created) == 1
    rev = cards.store.latest(created[0])
    assert rev.state is EditorialState.DRAFT and rev.assumptions == ()
    assert "Sessions in Redis." in (rev.conclusion or "")
    assert check(rev, cards.repo.path).result is Applicability.UNKNOWN
    assert import_decisions(cards.store, cards.repo_id, cards.repo.path, "dev") == []  # idempotent
    assert sorted(p.name for p in folder.iterdir()) == before  # PRISM files untouched


def test_no_prism_decisions(tmp_path: Path, cards: Cards) -> None:
    assert read_decisions(tmp_path) == []
