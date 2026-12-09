from __future__ import annotations

from collections import deque
from datetime import timedelta
from pathlib import Path

import pytest

from parallax.contracts import clock
from parallax.contracts.store import ConflictError
from parallax.store.sqlite import SqliteLedgerStore
from parallax.sync import SyncClient, SyncReadError
from parallax.sync.transport import FeedPage, Projection, RebuildRequired, Snapshot, Tombstone


class Script:
    scope = "test-viewer"

    def __init__(self) -> None:
        self.snapshots: deque[Snapshot] = deque()
        self.pages: deque[tuple[str, FeedPage | SyncReadError]] = deque()

    def snapshot(self) -> Snapshot:
        return self.snapshots.popleft()

    def pull(self, cursor: str) -> FeedPage:
        expected, page = self.pages.popleft()
        assert expected == cursor
        if isinstance(page, SyncReadError):
            raise page
        return page


OLD = Projection("old", "r1", {"title": "superseded"})
NEW = Projection("new", "r2", {"title": "current"})


def test_rebuild_discards_old_generation_and_replays_after_watermark(tmp_path: Path) -> None:
    transport = Script()
    transport.snapshots.extend((Snapshot("w1", "g1", (OLD,)), Snapshot("w2", "g2", (OLD,))))
    transport.pages.extend(
        (
            ("w1", FeedPage("stale", "g2", (OLD,), False)),
            ("w2", FeedPage("p2", "g2", (Tombstone("old"), NEW), True)),
            ("p2", FeedPage("p3", "g2", (), False)),
        )
    )
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        assert SyncClient(ledger, transport).rebuild() == (NEW,)
        with ledger.read_connection() as db:
            assert tuple(
                db.execute(
                    "SELECT cursor,snapshot_watermark,access_generation FROM sync_state"
                ).fetchone()
            ) == (
                "p3",
                "w2",
                "g2",
            )


def test_pulled_page_and_cursor_roll_back_together(tmp_path: Path) -> None:
    transport = Script()
    transport.snapshots.append(Snapshot("w1", "g1", (OLD,)))
    transport.pages.extend(
        (
            ("w1", FeedPage("p1", "g1", (), False)),
            ("p1", FeedPage("p2", "g1", (Tombstone("old"), NEW), False)),
        )
    )
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        client = SyncClient(ledger, transport)
        assert client.pull() == (OLD,)
        with ledger.write_transaction() as db:
            db.execute(
                "CREATE TRIGGER reject_cache BEFORE INSERT ON projection_cache "
                "BEGIN SELECT RAISE(ABORT, 'injected failure'); END"
            )
        with pytest.raises(ConflictError, match="injected failure"):
            client.pull()
        with ledger.read_connection() as db:
            assert db.execute("SELECT cursor FROM sync_state").fetchone()[0] == "p1"
            assert db.execute("SELECT publication_id FROM projection_cache").fetchone()[0] == "old"


def test_expired_and_unavailable_reads_only_invalidate_team_scope(tmp_path: Path) -> None:
    transport = Script()
    transport.snapshots.extend((Snapshot("w1", "g1", (OLD,)), Snapshot("w2", "g2", (NEW,))))
    transport.pages.extend(
        (
            ("w1", FeedPage("p1", "g1", (), False)),
            ("p1", RebuildRequired("expired")),
            ("w2", FeedPage("p2", "g2", (), False)),
            ("p2", SyncReadError("offline")),
        )
    )
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        client = SyncClient(ledger, transport)
        with ledger.write_transaction() as db:
            db.execute(
                "INSERT INTO outbox (scope,operation_id,expires_at,request_json) VALUES (?,?,?,?)",
                (transport.scope, "pending", "later", "{}"),
            )
            db.execute("INSERT INTO sync_state VALUES ('other','c','w','g',?)", (clock.now(),))
            db.execute("INSERT INTO projection_cache VALUES ('other','private-to-other','r','{}')")
        assert client.pull() == (OLD,)
        assert client.pull() == (NEW,)
        with pytest.raises(SyncReadError, match="offline"):
            client.pull()
        with ledger.read_connection() as db:
            assert db.execute("SELECT operation_id FROM outbox").fetchone()[0] == "pending"
            assert [row[0] for row in db.execute("SELECT scope FROM sync_state")] == ["other"]
            assert [row[0] for row in db.execute("SELECT scope FROM projection_cache")] == ["other"]


def test_expiry_after_24_hours_rebuilds_without_old_cursor(tmp_path: Path) -> None:
    transport = Script()
    transport.snapshots.extend((Snapshot("w1", "g1", (OLD,)), Snapshot("w2", "g1", (NEW,))))
    transport.pages.extend(
        (("w1", FeedPage("p1", "g1", (), False)), ("w2", FeedPage("p2", "g1", (), False)))
    )
    fake = clock.FakeClock()
    with clock.use_clock(fake), SqliteLedgerStore(tmp_path / "store") as ledger:
        client = SyncClient(ledger, transport)
        assert client.pull() == (OLD,)
        with ledger.write_transaction() as db:
            db.execute(
                "INSERT INTO outbox (scope,operation_id,expires_at,request_json) VALUES (?,?,?,?)",
                (transport.scope, "pending", "later", "{}"),
            )
        fake.advance(timedelta(hours=24, seconds=1))
        assert client.pull() == (NEW,)
        with ledger.read_connection() as db:
            assert db.execute("SELECT publication_id FROM projection_cache").fetchone()[0] == "new"
            assert db.execute("SELECT operation_id FROM outbox").fetchone()[0] == "pending"
