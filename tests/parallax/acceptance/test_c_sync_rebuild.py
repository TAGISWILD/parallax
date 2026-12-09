"""Run against a disposable Tandem PostgreSQL database and local web service."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from urllib.request import Request, urlopen

import pytest

from parallax.contracts.cards import CardSource
from parallax.sync import SyncClient, TandemTransport
from parallax.sync.transport import FeedPage, RebuildRequired, Snapshot
from tests.parallax.unit.cards.conftest import Cards

WORKSPACE = "02000000-0000-4000-8000-000000000001"
PUBLIC = "02000000-0000-4000-8000-000000000041"
SEALED = "02000000-0000-4000-8000-000000000042"
ALICE = "02000000-0000-4000-8000-000000000012"
ALICE_TOKEN = "s02-projection-alice"


def _sql(statement: str) -> None:
    result = subprocess.run(
        [
            os.environ["TANDEM_S05_TEST_PSQL"],
            "-d",
            os.environ["TANDEM_S05_TEST_DATABASE_URL"],
            "-X",
            "-q",
            "-v",
            "ON_ERROR_STOP=1",
        ],
        input=statement,
        text=True,
        capture_output=True,
        check=False,
        timeout=15,
    )
    assert result.returncode == 0, result.stderr


def _append(publication: str, *, old: bool = False) -> str:
    timestamp = "now() - interval '31 days'" if old else "now()"
    return f"""
        UPDATE parallax.workspace_state SET feed_head = feed_head + 1 WHERE workspace_id = '{WORKSPACE}';
        INSERT INTO parallax.feed (workspace_id, seq, kind, publication_id, recorded_at)
        SELECT workspace_id, feed_head, 'publication', '{publication}', {timestamp}
        FROM parallax.workspace_state WHERE workspace_id = '{WORKSPACE}';
    """


class LiveRebuild:
    def __init__(self, transport: TandemTransport, origin: str, cards: Cards) -> None:
        self.transport = transport
        self.scope = transport.scope
        self.origin = origin
        self.cards = cards
        self.snapshots = 0
        self.pages: list[FeedPage] = []

    def snapshot(self) -> Snapshot:
        snapshot = self.transport.snapshot()
        self.snapshots += 1
        # Rebuild content remains unpublished locally until catch-up completes.
        with self.cards.ledger.read_connection() as db:
            assert db.execute("SELECT count(*) FROM projection_cache").fetchone()[0] == 0
        if self.snapshots == 1:
            assert any(
                item.publication_id == PUBLIC and "title" in item.fields
                for item in snapshot.projections
            )
            _sql(f"""
                UPDATE parallax.audience_grant SET revoked_at = now()
                WHERE workspace_id = '{WORKSPACE}' AND publication_id = '{PUBLIC}'
                  AND grantee_id = '{ALICE}' AND field_name = 'title';
            """)
        elif self.snapshots == 2:
            _sql("BEGIN;" + _append(SEALED) + _append(PUBLIC) + "COMMIT;")
            request = Request(
                self.origin + "/api/parallax/v1/publications/" + PUBLIC,
                headers={"Authorization": f"Bearer {ALICE_TOKEN}"},
            )
            with urlopen(request, timeout=10) as response:
                current = json.load(response)
            assert "title" not in current["fields"]
        return snapshot

    def pull(self, cursor: str) -> FeedPage:
        page = self.transport.pull(cursor)
        self.pages.append(page)
        return page


@pytest.mark.skipif(
    not all(
        os.environ.get(name)
        for name in (
            "TANDEM_S05_TEST_PSQL",
            "TANDEM_S05_TEST_DATABASE_URL",
            "TANDEM_S05_TEST_WEB_ORIGIN",
            "TANDEM_S05_TEST_TANDEM_SOURCE",
        )
    ),
    reason="requires the disposable Tandem S05 stack",
)
def test_live_tandem_rebuild_catches_concurrent_writes_expiry_and_restore(cards: Cards) -> None:
    origin = os.environ["TANDEM_S05_TEST_WEB_ORIGIN"].rstrip("/")
    fixture = (
        Path(os.environ["TANDEM_S05_TEST_TANDEM_SOURCE"])
        / "db/tests/parallax_projection_fixtures.sql"
    )
    _sql("BEGIN;\n" + fixture.read_text(encoding="utf-8") + "\nCOMMIT;")
    alice = TandemTransport(origin, ALICE_TOKEN, page_size=1)
    bob = TandemTransport(origin, "s02-projection-bob")
    original = alice.snapshot()
    with pytest.raises(RebuildRequired):
        bob.pull(original.watermark)
    modified = ("A" if original.watermark[0] != "A" else "B") + original.watermark[1:]
    with pytest.raises(RebuildRequired):
        alice.pull(modified)

    draft = cards.store.create(cards.repo_id, "Private draft", "dev", CardSource.EXPLICIT, None)
    with cards.ledger.write_transaction() as db:
        db.execute(
            "INSERT INTO outbox (scope,operation_id,expires_at,request_json) VALUES (?,?,?,?)",
            (alice.scope, "pending", "later", "{}"),
        )
    racing = LiveRebuild(alice, origin, cards)
    client = SyncClient(cards.ledger, racing)
    fresh = client.rebuild()
    assert racing.snapshots == 2
    assert len(racing.pages) == 2 and racing.pages[0].has_more and not racing.pages[0].entries
    assert [entry.publication_id for entry in racing.pages[1].entries] == [PUBLIC]
    assert racing.pages[1].access_generation != original.access_generation
    assert all(item.publication_id != SEALED for item in fresh)
    assert "title" not in next(item.fields for item in fresh if item.publication_id == PUBLIC)

    expired = alice.snapshot()
    _sql("BEGIN;" + _append(PUBLIC, old=True) + "COMMIT;")
    with pytest.raises(RebuildRequired):
        alice.pull(expired.watermark)
    assert client.pull() == fresh and racing.snapshots == 3

    retained = alice.snapshot()
    _sql("BEGIN;" + _append(PUBLIC) + _append(PUBLIC) + "COMMIT;")
    _sql(f"""
        DELETE FROM parallax.feed AS feed USING parallax.workspace_state AS state
        WHERE feed.workspace_id = '{WORKSPACE}' AND state.workspace_id = feed.workspace_id
          AND feed.seq = state.feed_head - 1;
    """)
    with pytest.raises(RebuildRequired):
        alice.pull(retained.watermark)
    assert client.pull() == fresh and racing.snapshots == 4

    pre_restore = alice.snapshot()
    _sql(
        f"UPDATE parallax.workspace_state SET recovery_epoch = gen_random_uuid() WHERE workspace_id = '{WORKSPACE}';"
    )
    with pytest.raises(RebuildRequired):
        alice.pull(pre_restore.watermark)
    assert client.pull() == fresh and racing.snapshots == 5
    assert cards.store.revision(draft.revision_id) == draft
    with cards.ledger.read_connection() as db:
        assert db.execute("SELECT operation_id FROM outbox").fetchone()[0] == "pending"
