from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from parallax.cards import budget
from parallax.cards.store import SqliteCardStore
from parallax.contracts import CONTRACT_VERSION, clock
from parallax.contracts.cards import CardSource, EditorialState
from parallax.contracts.store import ConflictError, NotFoundError
from parallax.store.errors import IncompatibleStoreError
from parallax.store.migrate import MIGRATIONS, check_writable, migrate
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.unit.handoff.test_packet_render import make_world


@pytest.fixture
def linked(tmp_path: Path) -> Iterator[Any]:
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        w = make_world(ledger)
        cp = w.selection.selected_checkpoint
        se = ledger.session(cp.session_id)
        repo = ledger.task(se.task_id).repo_id
        cards = SqliteCardStore(ledger)
        card = cards.create(
            repo, "canary derived question", "fixture", CardSource.DISTILLED, se.task_id
        )
        with ledger.write_transaction() as c:
            c.execute(
                "INSERT INTO consent_generation VALUES ('fixture',1,?,NULL,'[]')", (clock.now(),)
            )
            c.execute("INSERT INTO distill_source_generation VALUES (?,0,0)", (cp.session_id,))
            c.execute(
                "INSERT INTO hosted_job VALUES ('job','fixture',1,?,?,0,?,?,?,'done',1)",
                (
                    cp.session_id,
                    cp.checkpoint_id,
                    b"",
                    clock.now(),
                    clock.format_time(clock.parse_time(clock.now()) + timedelta(hours=1)),
                ),
            )
            c.execute(
                "INSERT INTO dispatch_attempt VALUES ('attempt','job',?,?,'accepted',2,2,0)",
                (clock.now(), clock.now()),
            )
            c.execute("INSERT INTO distill_draft VALUES ('job',?,?)", (b"{}", clock.now()))
            c.execute("INSERT INTO distill_draft_projection VALUES ('job',?)", ("a" * 64,))
            c.execute(
                "INSERT INTO distill_card_origin VALUES ('job',?,?,?)",
                (card.card_id, card.revision_id, clock.now()),
            )
        yield ledger, cards, card, cp


@pytest.mark.parametrize("operation", ["update", "delete", "reuse"])
def test_origin_is_retained_and_cannot_be_rebound(linked: Any, operation: str) -> None:
    ledger, _cards, card, _cp = linked
    with pytest.raises(ConflictError), ledger.write_transaction() as c:
        if operation == "update":
            c.execute("UPDATE distill_card_origin SET card_id='other'")
        elif operation == "delete":
            c.execute("DELETE FROM distill_card_origin")
        else:
            c.execute("UPDATE hosted_job SET state='discarded'")
            c.execute(
                "INSERT INTO card VALUES (?,?,?)",
                (
                    card.card_id,
                    ledger.task(ledger.session(_cp.session_id).task_id).repo_id,
                    clock.now(),
                ),
            )


@pytest.mark.parametrize("operation", ["withdraw", "suppress", "generation", "discard"])
def test_discard_atomically_purges_human_descendants_and_search(
    linked: Any, operation: str
) -> None:
    ledger, cards, first, cp = linked
    revised = cards.revise(
        first.card_id,
        1,
        source=CardSource.HUMAN,
        state=EditorialState.CONCLUDED,
        conclusion="canary derived conclusion",
    )
    revised = cards.revise(first.card_id, 2, conclusion="canary revision three")
    attempt = ledger.session(cp.session_id).attempt_id
    before = budget.record(
        ledger, attempt, revised.revision_id, "fixture:prompt", "automatic", "entry", 90, "bound"
    )
    with ledger.write_transaction() as c:
        c.execute(
            "INSERT INTO evidence VALUES (?, 'evidence',0,'canary claim','head','procedure','ok','issuer','environment',NULL)",
            (revised.revision_id,),
        )
        c.execute(
            "INSERT INTO assumption VALUES (?,0,'evidence','canary assumption','required','file_digest',NULL)",
            (revised.revision_id,),
        )
        c.execute(
            "INSERT INTO anchor VALUES (?,0,0,?,'canary.py',NULL,'fixture','digest','required','file_digest',?,NULL)",
            (revised.revision_id, cards.repo_of(first.card_id), cp.observation_id),
        )
    cards.approve(revised.revision_id, "reviewer")
    cards.quarantine(first.card_id, "fixture")
    with ledger.write_transaction() as c:
        c.execute(
            "INSERT INTO card_conflict VALUES ('conflict',?,'canary scope',NULL,?)",
            (cards.repo_of(first.card_id), clock.now()),
        )
        c.execute("INSERT INTO card_conflict_member VALUES ('conflict',?)", (revised.revision_id,))
        c.execute(
            "INSERT INTO card_conflict_resolution VALUES ('resolution','conflict',?,'canary scope','reviewer',?)",
            (revised.revision_id, clock.now()),
        )
        if operation == "withdraw":
            c.execute("UPDATE consent_generation SET withdrawn_at=?", (clock.now(),))
        elif operation == "suppress":
            c.execute("UPDATE distill_source_generation SET suppressed=1")
        elif operation == "generation":
            c.execute("UPDATE distill_source_generation SET generation=generation+1")
        else:
            c.execute("UPDATE hosted_job SET state='discarded'")
        for table in (
            "card",
            "card_revision",
            "card_text",
            "evidence",
            "assumption",
            "anchor",
            "card_approval",
            "card_quarantine",
            "card_conflict_member",
            "card_conflict_resolution",
            "distill_draft",
            "distill_draft_projection",
        ):
            assert c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert c.execute("SELECT scope FROM card_conflict").fetchone() == ("[source suppressed]",)
        assert c.execute("SELECT card_id,revision_id FROM distill_card_origin").fetchone() == (
            first.card_id,
            first.revision_id,
        )
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []
        assert c.execute("SELECT state,length(payload) FROM hosted_job").fetchone() == (
            "discarded",
            0,
        )
    assert budget.spending(ledger, attempt) == before
    assert revised.revision_id in budget.delivered(ledger, attempt, "fixture:prompt")
    with pytest.raises(NotFoundError):
        cards.latest(first.card_id)


def test_purge_rolls_back_with_its_source_mutation(linked: Any) -> None:
    ledger, cards, first, _cp = linked
    with pytest.raises(RuntimeError), ledger.write_transaction() as c:
        c.execute("UPDATE consent_generation SET withdrawn_at=?", (clock.now(),))
        assert c.execute("SELECT COUNT(*) FROM card").fetchone()[0] == 0
        raise RuntimeError("simulate failure before commit")
    assert cards.latest(first.card_id) == first


def test_origin_requires_real_source_identity_and_distilled_initial_draft(linked: Any) -> None:
    ledger, cards, _first, _cp = linked
    other_repo = ledger.register_repo("/other/.git", "other")
    wrong = cards.create(other_repo.repo_id, "wrong repo", "fixture", CardSource.HUMAN, None)
    with pytest.raises(ConflictError), ledger.write_transaction() as c:
        c.execute(
            "INSERT INTO distill_card_origin VALUES ('other',?,?,?)",
            (wrong.card_id, wrong.revision_id, clock.now()),
        )
    with pytest.raises(ConflictError), ledger.write_transaction() as c:
        c.execute("UPDATE card_revision SET state='concluded'")


def test_v4_upgrade_is_once_and_old_writer_is_refused(tmp_path: Path) -> None:
    root = tmp_path / "store"
    root.mkdir(mode=0o700)
    from parallax.store.limits import DB_FILENAME

    conn = sqlite3.connect(root / DB_FILENAME, isolation_level=None)
    assert migrate(conn, root / "migration.lock", migrations=MIGRATIONS[:4]).to_version == 4
    conn.close()
    for _ in range(2):
        with SqliteLedgerStore(root) as ledger:
            assert ledger.contract_version == CONTRACT_VERSION
    with pytest.raises(IncompatibleStoreError):
        check_writable(5, 4)


def test_purge_dependency_inventory_requires_review_for_new_card_references(linked: Any) -> None:
    ledger, _cards, _first, _cp = linked
    with ledger.read_connection() as c:
        names = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        references = {
            (name, row[2])
            for name in names
            for row in c.execute(f'PRAGMA foreign_key_list("{name}")')
            if row[2] in {"card", "card_revision", "evidence", "assumption"}
        }
    assert references == {
        ("card_revision", "card"),
        ("card_revision", "card_revision"),
        ("evidence", "card_revision"),
        ("assumption", "card_revision"),
        ("assumption", "evidence"),
        ("anchor", "assumption"),
        ("card_approval", "card_revision"),
        ("applicability_check", "card_revision"),
        ("card_quarantine", "card"),
        ("card_quarantine", "card_revision"),
        ("card_conflict_member", "card_revision"),
        ("card_conflict_resolution", "card_revision"),
    }


def test_v4_delivery_rows_and_budgets_survive_migration(tmp_path: Path) -> None:
    root = tmp_path / "store"
    root.mkdir()
    with sqlite3.connect(root / "fixture.db", isolation_level=None) as c:
        migrate(c, root / "lock", migrations=MIGRATIONS[:4])
        c.execute("PRAGMA foreign_keys=ON")
        c.execute(
            "INSERT INTO repo_registration VALUES ('repo','store','/repo/.git','repo',NULL,?)",
            (clock.now(),),
        )
        c.execute(
            "INSERT INTO task VALUES ('task','repo','goal','active',0,NULL,NULL,NULL,?)",
            (clock.now(),),
        )
        c.execute("INSERT INTO attempt VALUES ('attempt','task',1,'initial',?)", (clock.now(),))
        c.execute("INSERT INTO card VALUES ('card','repo',?)", (clock.now(),))
        c.execute(
            "INSERT INTO card_revision VALUES ('revision','card',1,'author','human','question',NULL,'draft',NULL,NULL,NULL,?)",
            (clock.now(),),
        )
        c.execute(
            "INSERT INTO card_delivery VALUES ('delivery','attempt','revision','fixture:prompt','automatic','entry',99,'bound',?)",
            (clock.now(),),
        )
        before = c.execute("SELECT * FROM card_delivery").fetchall()
        assert migrate(c, root / "lock").to_version == CONTRACT_VERSION
        assert c.execute("SELECT * FROM card_delivery").fetchall() == before
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize(
    "mode,kind", [("automatic", "entry"), ("deliberate", "entry"), ("automatic", "expansion")]
)
def test_purged_revision_cannot_be_delivered_again(linked: Any, mode: str, kind: str) -> None:
    ledger, _cards, first, cp = linked
    attempt = ledger.session(cp.session_id).attempt_id
    budget.record(
        ledger, attempt, first.revision_id, "fixture:prompt", "automatic", "entry", 20, "bound"
    )
    with ledger.write_transaction() as c:
        c.execute("UPDATE hosted_job SET state='discarded'")
    with pytest.raises(ConflictError), ledger.write_transaction() as c:
        c.execute(
            "INSERT INTO card_delivery VALUES ('bad',?,?, 'fixture:prompt',?,?,1,'bound',?)",
            (attempt, first.revision_id, mode, kind, clock.now()),
        )
    budget.record(
        ledger, attempt, first.revision_id, "fixture:prompt", "control", "notice", 10, "bound"
    )
    assert budget.spending(ledger, attempt).control_used == 10


def test_purge_marks_only_affected_conflicts_and_allows_reresolution(linked: Any) -> None:
    ledger, cards, first, _cp = linked
    repo = cards.repo_of(first.card_id)
    second = cards.create(repo, "second", "human", CardSource.HUMAN, None)
    third = cards.create(repo, "third", "human", CardSource.HUMAN, None)
    with ledger.write_transaction() as c:
        for conflict in ("affected", "unrelated"):
            c.execute(
                "INSERT INTO card_conflict VALUES (?,?,'scope',NULL,?)",
                (conflict, repo, clock.now()),
            )
        c.execute("INSERT INTO card_conflict_purge VALUES ('unrelated','needs_review')")
        for revision in (first, second, third):
            c.execute(
                "INSERT INTO card_conflict_member VALUES ('affected',?)", (revision.revision_id,)
            )
        c.execute("UPDATE hosted_job SET state='discarded'")
        assert dict(c.execute("SELECT * FROM card_conflict_purge")) == {
            "affected": "needs_review",
            "unrelated": "needs_review",
        }
        c.execute(
            "INSERT INTO card_conflict_resolution VALUES ('r','affected',?,'[source suppressed]','human',?)",
            (second.revision_id, clock.now()),
        )
        assert c.execute(
            "SELECT state FROM card_conflict_purge WHERE conflict_id='affected'"
        ).fetchone() == ("reviewed",)
        c.execute("UPDATE hosted_job SET state='discarded'")
        assert c.execute(
            "SELECT state FROM card_conflict_purge WHERE conflict_id='affected'"
        ).fetchone() == ("reviewed",)
        assert c.execute("PRAGMA foreign_key_check").fetchall() == []


@pytest.mark.parametrize("column", ["created_at", "expires_at"])
def test_capture_deadline_cannot_be_extended(linked: Any, column: str) -> None:
    ledger, _cards, _first, _cp = linked
    with pytest.raises(ConflictError), ledger.write_transaction() as c:
        c.execute(f"UPDATE hosted_job SET {column}=?", ("2099-01-01T00:00:00.000Z",))
    with ledger.write_transaction() as c:
        c.execute(f"UPDATE hosted_job SET {column}={column}")


@pytest.mark.parametrize(
    "mode,kind", [("automatic", "entry"), ("automatic", "expansion"), ("deliberate", "entry")]
)
def test_expired_origin_cannot_accept_content_receipts(linked: Any, mode: str, kind: str) -> None:
    ledger, _cards, first, cp = linked
    attempt = ledger.session(cp.session_id).attempt_id
    with ledger.read_connection() as c:
        expires = c.execute("SELECT expires_at FROM hosted_job").fetchone()[0]
    with pytest.raises(ConflictError), ledger.write_transaction() as c:
        c.execute(
            "INSERT INTO card_delivery VALUES ('late',?,?, 'fixture:prompt',?,?,5,'bound',?)",
            (attempt, first.revision_id, mode, kind, expires),
        )
    assert ledger.conn.execute("SELECT COUNT(*) FROM card_delivery").fetchone()[0] == 0


def test_delivery_label_survives_content_purge(linked: Any) -> None:
    ledger, cards, first, cp = linked
    revision = cards.revise(first.card_id, 1, source=CardSource.HUMAN, conclusion="reviewed")
    attempt = ledger.session(cp.session_id).attempt_id
    budget.record(
        ledger, attempt, revision.revision_id, "fixture:prompt", "automatic", "entry", 20, "bound"
    )
    with ledger.write_transaction() as c:
        c.execute("UPDATE hosted_job SET state='discarded'")
        assert c.execute("SELECT card_id,revision_no FROM card_delivery_reference").fetchone() == (
            first.card_id,
            2,
        )
    budget.record(
        ledger, attempt, revision.revision_id, "fixture:prompt", "control", "notice", 5, "bound"
    )
    assert ledger.conn.execute("SELECT COUNT(*) FROM card_delivery_reference").fetchone()[0] == 2


@pytest.mark.parametrize("offset_ms", [0, 1])
def test_origin_insert_at_or_after_expiry_rolls_back_card_content(
    tmp_path: Path, offset_ms: int
) -> None:
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        w = make_world(ledger)
        cp = w.selection.selected_checkpoint
        session = ledger.session(cp.session_id)
        repo = ledger.task(session.task_id).repo_id
        expires = clock.format_time(clock.parse_time(clock.now()) + timedelta(hours=1))
        receipt = clock.format_time(clock.parse_time(expires) + timedelta(milliseconds=offset_ms))
        with ledger.write_transaction() as c:
            c.execute(
                "INSERT INTO consent_generation VALUES ('fixture',1,?,NULL,'[]')", (clock.now(),)
            )
            c.execute("INSERT INTO distill_source_generation VALUES (?,0,0)", (cp.session_id,))
            c.execute(
                "INSERT INTO hosted_job VALUES ('late-job','fixture',1,?,?,0,?,?,?,'done',1)",
                (cp.session_id, cp.checkpoint_id, b"", clock.now(), expires),
            )
            c.execute(
                "INSERT INTO dispatch_attempt VALUES ('late-attempt','late-job',?,?,'accepted',2,2,0)",
                (clock.now(), clock.now()),
            )
            c.execute("INSERT INTO distill_draft VALUES ('late-job',?,?)", (b"{}", clock.now()))
            c.execute("INSERT INTO distill_draft_projection VALUES ('late-job',?)", ("a" * 64,))
        with pytest.raises(ConflictError), ledger.write_transaction() as c:
            c.execute("INSERT INTO card VALUES ('late-card',?,?)", (repo, clock.now()))
            c.execute(
                "INSERT INTO card_revision VALUES ('late-revision','late-card',1,'author','distilled','late canary',NULL,'draft',NULL,NULL,?,?)",
                (session.task_id, clock.now()),
            )
            c.execute("INSERT INTO card_text VALUES ('late-revision','late canary','','')")
            c.execute(
                "INSERT INTO card_quarantine VALUES ('q','late-card',NULL,'review',?,NULL)",
                (clock.now(),),
            )
            c.execute(
                "INSERT INTO distill_card_origin VALUES ('late-job','late-card','late-revision',?)",
                (receipt,),
            )
        for table in (
            "card",
            "card_revision",
            "card_text",
            "card_quarantine",
            "distill_card_origin",
        ):
            assert ledger.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        assert ledger.conn.execute("PRAGMA foreign_key_check").fetchall() == []
