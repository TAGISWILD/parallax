"""Independent outbox recovery checks against the disposable Stage C Tandem stack (issue #29).

Each run creates its own workspace, repository and publishers, so it can share the
S09 database with the access matrix. Server rows are read back to show that a replay
or recovery never creates a second revision or retires another publisher's work.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from uuid import NAMESPACE_URL, uuid4, uuid5

import pytest
from typer.testing import CliRunner

from parallax.cards.publish import preview
from parallax.cli import app
from parallax.sync.outbox import Outbox, team_fields
from parallax.sync.transport import Receipt, SyncReadError, TandemTransport
from tests.parallax.acceptance.test_c_production_roles_and_tenant_boundaries import (
    ENDPOINTS,
    Matrix,
)
from tests.parallax.unit.cards.conftest import Cards
from tests.parallax.unit.cards.conftest import cards as cards


@pytest.mark.skipif(
    os.environ.get("TANDEM_S09_COMPOSE") != "1"
    or not all(os.environ.get(name) for name in ENDPOINTS),
    reason="requires the disposable Tandem S09 compose stack",
)
def test_recovery_never_duplicates_or_takes_over_a_publication(
    cards: Cards, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    matrix = Matrix(tmp_path)
    matrix.wait_for_services()
    sql, origin = matrix.sql, matrix.web
    workspace, repo = str(uuid4()), str(uuid4())
    author, colleague = str(uuid4()), str(uuid4())
    first, second, other = (f"recovery-{uuid4().hex}" for _ in range(3))
    sql(
        f"INSERT INTO workspace (id,slug,name) VALUES "
        f"('{workspace}','recovery-{workspace[:8]}','Recovery');"
        f"INSERT INTO repo (id,workspace_id,name) VALUES ('{repo}','{workspace}','recovery');"
        f"INSERT INTO principal (id,kind,display_name) VALUES "
        f"('{author}','human','Author'),('{colleague}','human','Colleague');"
        f"INSERT INTO membership (workspace_id,principal_id,role) VALUES "
        f"('{workspace}','{author}','maintainer'),('{workspace}','{colleague}','maintainer');"
    )
    for token, principal in ((first, author), (second, author), (other, colleague)):
        sql(
            "INSERT INTO api_token (workspace_id,principal_id,kind,hash,scopes,last_used_at) "
            f"VALUES ('{workspace}','{principal}','cli_session',sha256('{token}'),"
            "'{parallax:publish,parallax:read}',now());"
        )

    def server(card: str) -> str:
        """Publication version, revision count and submit receipt count."""
        publication = uuid5(NAMESPACE_URL, f"urn:parallax:{repo}:publication:{card}")
        return sql(
            "SELECT coalesce((SELECT version::text FROM parallax.publication "
            f"WHERE publication_id='{publication}'),'-'),"
            "(SELECT count(*) FROM parallax.publication_revision "
            f"WHERE publication_id='{publication}'),"
            "(SELECT count(*) FROM parallax.operation_receipt "
            f"WHERE workspace_id='{workspace}' AND action='submit' AND result='applied')"
        )

    def expire(operation: str) -> None:
        sql(
            "UPDATE parallax.operation_ticket SET expires_at=now()-interval '1 second' "
            f"WHERE operation_id='{operation}';"
        )

    apply = TandemTransport.apply
    lose = False

    def maybe_lose(client: TandemTransport, request: dict[str, object]) -> Receipt:
        nonlocal lose
        receipt = apply(client, request)
        if lose and request["action"] == "submit":
            lose = False
            raise SyncReadError("response dropped after the server answered")
        return receipt

    monkeypatch.setattr(TandemTransport, "apply", maybe_lose)
    ledger = cards.ledger
    author_one = Outbox(ledger, TandemTransport(origin, first))
    author_two = Outbox(ledger, TandemTransport(origin, second))
    colleague_box = Outbox(ledger, TandemTransport(origin, other))

    # Fresh confirmation: a replacement login recovers a committed submission only on "yes".
    card = cards.concluded("Does recovery ask again?", "It does")
    revision = cards.store.latest(card).revision_id
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_HOME", str(ledger.root))

    def cli(*args: str, text: str, code: int) -> str:
        result = CliRunner().invoke(app, ["--cwd", str(cards.repo.path), "sync", *args], input=text)
        assert result.exit_code == code, (result.output, result.exception)
        return result.stdout

    def publish(*, answer: str, code: int) -> str:
        return cli("publish", revision, "--repo", repo, text=answer, code=code)

    def intents() -> list[tuple[str, str]]:
        with ledger.read_connection() as db:
            return db.execute(
                "SELECT operation_id,state FROM sync_intent ORDER BY rowid"
            ).fetchall()

    cli("login", "--origin", origin, "--token-stdin", text=first + "\n", code=0)
    lose = True
    assert json.loads(publish(answer="y\n", code=3))["state"] == "pending"
    cli("login", "--origin", origin, "--token-stdin", text=second + "\n", code=0)
    before = intents()
    publish(answer="n\n", code=1)
    assert intents() == before
    assert json.loads(publish(answer="y\n", code=0))["result"] == "reconciled"
    assert server(card) == "1|1|1"

    def new_card() -> tuple[str, str]:
        card_id = cards.concluded("What did recovery show?", "The operation was reviewed")
        return card_id, cards.store.latest(card_id).revision_id

    def revise(card_id: str) -> str:
        current = cards.store.latest(card_id)
        return cards.store.revise(
            card_id, current.revision_no, conclusion="The update was reviewed"
        ).revision_id

    def publish_revision(box: Outbox, revision_id: str, version: int | None = None) -> str:
        reviewed = cards.store.revision(revision_id)
        return box.publish(
            repo,
            reviewed.card_id,
            revision_id,
            team_fields(preview(cards.store, reviewed, "team")),
            version,
        )

    # Lost response: the same envelope replays without a second revision.
    card, revision = new_card()
    lose = True
    operation = publish_revision(author_one, revision)
    author_one.flush()
    assert author_one.operation(operation)["state"] == "pending"
    author_one.flush()
    assert author_one.operation(operation)["result"] == "applied"
    assert server(card) == "1|1|2"

    # Expired after commit: replay cannot answer, but the receipt lookup finds the commit
    # at once, so the entry is applied and no second ticket is minted.
    card, revision = new_card()
    lose = True
    operation = publish_revision(author_one, revision)
    author_one.flush()
    expire(operation)
    author_one.flush()
    assert author_one.operation(operation)["result"] == "applied"
    assert publish_revision(author_one, revision) == operation
    assert server(card).startswith("1|1|")

    # Expired before delivery: fresh tickets, one revision.
    card, revision = new_card()
    operation = publish_revision(author_one, revision)
    with ledger.read_connection() as db:
        queued = db.execute(
            "SELECT operation_id FROM outbox WHERE scope=?", (author_one.scope,)
        ).fetchall()
    for (ticket,) in queued:
        expire(ticket)
    author_one.flush()
    assert author_one.operation(operation)["state"] == "review"
    again = publish_revision(author_one, revision)
    author_one.flush()
    assert again != operation and author_one.operation(again)["result"] == "applied"
    assert server(card).startswith("1|1|")

    # Version conflict, including a version for a publication that does not exist.
    card, revision = new_card()
    operation = publish_revision(author_one, revision, version=1)
    author_one.flush()
    assert author_one.operation(operation)["result"] == "conflict"
    assert author_one.operation(operation)["object_version"] is None
    again = publish_revision(author_one, revision)
    author_one.flush()
    assert author_one.operation(again)["result"] == "applied"
    revision = revise(card)
    operation = publish_revision(author_one, revision, version=0)
    author_one.flush()
    assert author_one.operation(operation)["result"] == "conflict"
    assert publish_revision(author_one, revision, version=0) == operation
    again = publish_revision(author_one, revision, version=1)
    author_one.flush()
    assert author_one.operation(again)["result"] == "applied"
    assert server(card).startswith("2|2|")

    # A registration shared with a pending revision survives a newer replacement revision.
    card, older = new_card()
    newer = revise(card)
    pending = publish_revision(author_one, older)
    later = publish_revision(author_two, newer)
    assert author_one.operation(pending)["state"] == "pending"
    author_one.flush()
    author_two.flush()
    assert author_one.operation(pending)["result"] == "applied"
    assert author_two.operation(later)["result"] == "dependency_requires_review"
    with pytest.raises(ValueError, match="--expected-version 1"):
        publish_revision(author_two, newer)
    again = publish_revision(author_two, newer, version=1)
    author_two.flush()
    assert author_two.operation(again)["result"] == "applied"
    assert server(card).startswith("2|2|")

    # Another publisher cannot retire the author's queued envelopes or take the card.
    card, revision = new_card()
    operation = publish_revision(author_one, revision)
    theirs = publish_revision(colleague_box, revision)
    assert theirs != operation and author_one.operation(operation)["state"] == "pending"
    author_one.flush()
    colleague_box.flush()
    assert author_one.operation(operation)["result"] == "applied"
    assert colleague_box.operation(theirs)["state"] == "review"
    with pytest.raises(ValueError, match="unavailable"):
        publish_revision(colleague_box, revise(card), version=1)
    assert server(card).startswith("1|1|")
