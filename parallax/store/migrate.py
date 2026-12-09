"""Numbered schema migrations under an exclusive lock (P1 S01; v5 §9).

* Migrations are applied in order, all of them inside one ``BEGIN EXCLUSIVE``
  transaction, while holding an inter-process lock file. The version is re-read
  after the lock is taken, so concurrent first opens migrate exactly once.
* ``schema_meta`` records ``contract_version``, ``store_id`` and ``created_at``.
* A client whose code is older than the store's ``contract_version`` must not write
  (v5 §9 "refuse incompatible old writers"): it gets ``IncompatibleStoreError``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import NamedTuple

from parallax.contracts import CONTRACT_VERSION, clock, ids
from parallax.contracts.schema import load_schema
from parallax.store.errors import CorruptStoreError, IncompatibleStoreError
from parallax.store.limits import MIGRATION_LOCK_TIMEOUT_MS, Mode
from parallax.store.lock import FileLock


class Migration(NamedTuple):
    version: int
    name: str


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "local_v1.sql"),
    Migration(2, "002_checkpoint_ownership.sql"),
    Migration(3, "003_cards.sql"),
    Migration(4, "004_jobs.sql"),
    Migration(5, "005_distilled_cards.sql"),
    Migration(6, "006_working_notes.sql"),
    Migration(7, "007_understanding.sql"),
    Migration(8, "008_transcripts.sql"),
    Migration(9, "009_transcript_integrity.sql"),
    Migration(10, "010_sync.sql"),
    Migration(11, "011_projection_cache_expiry.sql"),
    Migration(12, "012_sync_intents.sql"),
    Migration(13, "013_sync_delivery.sql"),
    Migration(14, "014_sync_intent_origin.sql"),
    Migration(15, "015_note_anchor.sql"),
)

UPGRADE_HINT = "Upgrade Parallax (pip install -U parallax-ctx) before writing to this store."


class MigrationResult(NamedTuple):
    store_id: str
    from_version: int
    to_version: int


def split_statements(sql: str) -> list[str]:
    """Split a script into complete statements (trigger bodies stay whole)."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql.splitlines():
        buffer.append(line)
        candidate = "\n".join(buffer).strip()
        if candidate and sqlite3.complete_statement(candidate):
            statements.append(candidate)
            buffer = []
    rest = "\n".join(buffer).strip()
    if rest and any(
        not line.strip().startswith("--") for line in rest.splitlines() if line.strip()
    ):
        raise ValueError(f"incomplete SQL statement at end of script: {rest[:60]!r}")
    return statements


def _check_sequence(migrations: Sequence[Migration]) -> int:
    versions = [m.version for m in migrations]
    if versions != list(range(1, len(versions) + 1)):
        raise ValueError(f"migrations must be numbered 1..n without gaps, got {versions}")
    return versions[-1]


def read_version(conn: sqlite3.Connection) -> int:
    """The store's contract version; 0 for an empty database."""
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "schema_meta" not in names:
        if names:
            raise CorruptStoreError("the database has tables but no schema_meta")
        return 0
    row = conn.execute("SELECT value FROM schema_meta WHERE key = 'contract_version'").fetchone()
    if row is None:
        raise CorruptStoreError("schema_meta has no contract_version")
    try:
        return int(row[0])
    except ValueError:
        raise CorruptStoreError(f"invalid contract_version {row[0]!r}") from None


def read_store_id(conn: sqlite3.Connection) -> str:
    row = conn.execute("SELECT value FROM schema_meta WHERE key = 'store_id'").fetchone()
    if row is None or not ids.is_id(str(row[0])):
        raise CorruptStoreError("schema_meta has no valid store_id")
    return str(row[0])


def check_writable(store_version: int, code_version: int) -> None:
    if store_version > code_version:
        raise IncompatibleStoreError(
            f"this store uses contract version {store_version}, but this Parallax only "
            f"supports up to {code_version}. {UPGRADE_HINT}"
        )


def _check_lineage(conn: sqlite3.Connection, version: int, migrations: Sequence[Migration]) -> None:
    """The two experimental v6 layouts are not interchangeable just by number."""
    if not any(m.name == "006_working_notes.sql" for m in migrations):
        return
    required = {6: "working_note", 7: "understanding_revision", 8: "transcript_source"}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for at, table in required.items():
        if version >= at and table not in tables:
            raise IncompatibleStoreError(
                "incompatible experimental migration lineage; preserve this store and "
                "use its original client until an explicit conversion is reviewed"
            )
    if version >= 8:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(transcript_source)")}
        if "start_line" not in columns:
            raise IncompatibleStoreError("transcript store has no task capture boundary")

    if version >= 9:
        columns = {r[1] for r in conn.execute("PRAGMA table_info(transcript_source)")}
        if not {"file_identity", "prefix_bytes", "prefix_sha256"} <= columns:
            raise IncompatibleStoreError("transcript store has no source integrity fields")


_SYNC_TABLES = {"sync_state", "projection_cache", "outbox"}


def _check_sync_schema(conn: sqlite3.Connection, tables: set[str], version: int) -> None:
    columns = {row[1] for row in conn.execute("PRAGMA table_info(sync_state)")}
    indexes = {row[1] for row in conn.execute("PRAGMA index_list(sync_intent)")}
    delivery = {row[1] for row in conn.execute("PRAGMA table_info(outbox)")}
    intent_columns = {row[1] for row in conn.execute("PRAGMA table_info(sync_intent)")}
    if (
        not _SYNC_TABLES.issubset(tables)
        or ("validated_at" in columns) != (version >= 11)
        or ("sync_intent" in tables) != (version >= 12)
        or ("sync_intent_object" in indexes) != (version >= 12)
        or ({"card_id", "attempted"} <= delivery) != (version >= 13)
        or ("origin" in intent_columns) != (version >= 14)
    ):
        raise IncompatibleStoreError("sync schema does not match the store's contract version")


def _check_note_anchor(conn: sqlite3.Connection, tables: set[str], version: int) -> None:
    if "working_note" not in tables:
        return
    columns = {row[1] for row in conn.execute("PRAGMA table_info(working_note)")}
    if ("checkpoint_id" in columns) != (version >= 15):
        raise IncompatibleStoreError("working note schema does not match the store's contract")


def _pending_migrations(
    conn: sqlite3.Connection, version: int, migrations: Sequence[Migration]
) -> list[Migration]:
    if version < 5 or not any(m.name == "010_sync.sql" for m in migrations):
        _check_lineage(conn, version, migrations)
        return list(migrations[version:])

    tables = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    if version <= 7 and tables & (_SYNC_TABLES | {"sync_intent"}):
        # The original p6 numbered its sync migrations 5–7. Run the missing
        # main migrations before applying any remaining sync migrations.
        if tables & {
            "distill_card_origin",
            "working_note",
            "understanding_revision",
            "transcript_source",
        }:
            raise IncompatibleStoreError("store has both colliding migration histories")
        sync_version = version + 5
        _check_sync_schema(conn, tables, sync_version)
        return [*migrations[4:9], *migrations[sync_version:]]

    # A main client could carry an original p6 v5 store on to 8 or 9.
    if version <= 9 and tables & (_SYNC_TABLES | {"sync_intent"}):
        raise IncompatibleStoreError("store has both colliding migration histories")
    _check_lineage(conn, version, migrations)
    if version >= 10:
        _check_sync_schema(conn, tables, version)
        _check_note_anchor(conn, tables, version)
    return list(migrations[version:])


def migrate(
    conn: sqlite3.Connection,
    lock_path: Path,
    mode: Mode = "cli",
    *,
    migrations: Sequence[Migration] = MIGRATIONS,
    loader: Callable[[str], str] = load_schema,
) -> MigrationResult:
    """Bring the store up to the code's version, or refuse if the store is newer."""
    target = _check_sequence(migrations)
    current = read_version(conn)
    check_writable(current, target)
    if current == target:
        _pending_migrations(conn, current, migrations)
        return MigrationResult(read_store_id(conn), current, current)

    with FileLock(lock_path, MIGRATION_LOCK_TIMEOUT_MS[mode]):
        conn.execute("BEGIN EXCLUSIVE")
        try:
            start = read_version(conn)  # another process may have migrated meanwhile
            check_writable(start, target)
            for migration in _pending_migrations(conn, start, migrations):
                for statement in split_statements(loader(migration.name)):
                    conn.execute(statement)
            _pending_migrations(conn, target, migrations)
            now = clock.now()
            conn.execute(
                "INSERT INTO schema_meta(key, value) VALUES ('contract_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(target),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('store_id', ?)",
                (ids.new_id(),),
            )
            conn.execute(
                "INSERT OR IGNORE INTO schema_meta(key, value) VALUES ('created_at', ?)", (now,)
            )
            store_id = read_store_id(conn)
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
    return MigrationResult(store_id, start, target)


assert MIGRATIONS[-1].version == CONTRACT_VERSION, "add a migration when bumping the contract"
