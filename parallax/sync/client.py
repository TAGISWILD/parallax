"""Apply current Tandem projections without exposing a partial rebuild."""

from __future__ import annotations

import json
import sqlite3
from datetime import timedelta

from parallax.contracts import clock
from parallax.contracts.sync import SyncState
from parallax.store.lock import FileLock
from parallax.store.sqlite import SqliteLedgerStore
from parallax.sync.transport import (
    FeedPage,
    Projection,
    RebuildRequired,
    SyncReadError,
    SyncTransport,
    Tombstone,
)


class SyncClient:
    def __init__(self, ledger: SqliteLedgerStore, transport: SyncTransport) -> None:
        self._ledger = ledger
        self._transport = transport
        self._scope = transport.scope

    def pull(self) -> tuple[Projection, ...]:
        """Return team content only after a successful online authorization check."""
        with FileLock(self._ledger.root / "sync-reconcile.lock", 5000):
            self._expire_cache()
            try:
                state = self._state()
                if state is not None:
                    try:
                        return self._pull_from(state)
                    except RebuildRequired:
                        pass
                return self._rebuild()
            except SyncReadError:
                self._invalidate()
                raise

    def rebuild(self) -> tuple[Projection, ...]:
        """Replace only this credential's team projections from a fresh snapshot."""
        with FileLock(self._ledger.root / "sync-reconcile.lock", 5000):
            self._expire_cache()
            return self._rebuild()

    def _expire_cache(self) -> None:
        cutoff = clock.format_time(clock.parse_time(clock.now()) - timedelta(hours=24))
        with self._ledger.write_transaction() as db:
            db.execute("DELETE FROM sync_state WHERE validated_at<=?", (cutoff,))

    def _state(self) -> SyncState | None:
        with self._ledger.read_connection() as db:
            row = db.execute(
                "SELECT cursor, snapshot_watermark, access_generation FROM sync_state WHERE scope=?",
                (self._scope,),
            ).fetchone()
        return SyncState(row[0], row[1], row[2], "none") if row is not None else None

    def _invalidate(self) -> None:
        with self._ledger.write_transaction() as db:
            db.execute("DELETE FROM sync_state WHERE scope=?", (self._scope,))

    def _page(self, cursor: str, generation: str) -> FeedPage:
        page = self._transport.pull(cursor)
        if page.access_generation != generation:
            raise RebuildRequired("Publication access changed during sync.")
        if page.has_more and page.cursor == cursor:
            raise SyncReadError("Tandem returned a feed page without progress.")
        return page

    def _upsert(self, db: sqlite3.Connection, item: Projection) -> None:
        db.execute(
            "INSERT INTO projection_cache(scope,publication_id,revision_id,fields_json) VALUES (?,?,?,?) "
            "ON CONFLICT(scope,publication_id) DO UPDATE SET "
            "revision_id=excluded.revision_id, fields_json=excluded.fields_json",
            (
                self._scope,
                item.publication_id,
                item.revision_id,
                json.dumps(item.fields, allow_nan=False),
            ),
        )

    def _pull_from(self, state: SyncState) -> tuple[Projection, ...]:
        cursor = state.cursor
        while True:
            page = self._page(cursor, state.access_generation)
            with self._ledger.write_transaction() as db:
                for entry in page.entries:
                    if isinstance(entry, Tombstone):
                        db.execute(
                            "DELETE FROM projection_cache WHERE scope=? AND publication_id=?",
                            (self._scope, entry.publication_id),
                        )
                    else:
                        self._upsert(db, entry)
                db.execute(
                    "UPDATE sync_state SET cursor=?,validated_at=? WHERE scope=?",
                    (page.cursor, clock.now(), self._scope),
                )
            if not page.has_more:
                with self._ledger.read_connection() as db:
                    rows = db.execute(
                        "SELECT publication_id,revision_id,fields_json FROM projection_cache "
                        "WHERE scope=? ORDER BY publication_id",
                        (self._scope,),
                    ).fetchall()
                return tuple(Projection(row[0], row[1], json.loads(row[2])) for row in rows)
            cursor = page.cursor

    def _rebuild(self) -> tuple[Projection, ...]:
        self._invalidate()
        for _ in range(3):
            snapshot = self._transport.snapshot()
            contents = {item.publication_id: item for item in snapshot.projections}
            cursor = snapshot.watermark
            try:
                while True:
                    page = self._page(cursor, snapshot.access_generation)
                    for entry in page.entries:
                        if isinstance(entry, Tombstone):
                            contents.pop(entry.publication_id, None)
                        else:
                            contents[entry.publication_id] = entry
                    cursor = page.cursor
                    if not page.has_more:
                        break
            except RebuildRequired:
                continue
            with self._ledger.write_transaction() as db:
                db.execute(
                    "INSERT INTO sync_state(scope,cursor,snapshot_watermark,access_generation,validated_at) "
                    "VALUES (?,?,?,?,?)",
                    (
                        self._scope,
                        cursor,
                        snapshot.watermark,
                        snapshot.access_generation,
                        clock.now(),
                    ),
                )
                for item in contents.values():
                    self._upsert(db, item)
            return tuple(contents[key] for key in sorted(contents))
        raise RebuildRequired("Tandem publication access kept changing during rebuild.")
