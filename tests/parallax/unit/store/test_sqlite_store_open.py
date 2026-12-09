"""P1 S01: fresh store, re-open, migration lock contention, old-writer refusal."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import threading
from dataclasses import replace
from pathlib import Path

import pytest

from parallax.contracts import CONTRACT_VERSION, ids
from parallax.contracts.schema import load_schema
from parallax.contracts.store import IncompatibleStoreError
from parallax.store.connect import connect
from parallax.store.errors import CorruptStoreError, MigrationLockedError, StoreError
from parallax.store.limits import DB_FILENAME, MIGRATION_LOCK_FILENAME
from parallax.store.lock import FileLock
from parallax.store.migrate import MIGRATIONS, Migration, migrate, read_version, split_statements
from parallax.store.sqlite import SqliteLedgerStore

REPO_ROOT = Path(__file__).resolve().parents[4]


def meta(path: Path) -> dict[str, str]:
    with sqlite3.connect(path) as conn:
        return dict(conn.execute("SELECT key, value FROM schema_meta").fetchall())


def tables(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}


def pragma(conn: sqlite3.Connection, name: str) -> object:
    return conn.execute(f"PRAGMA {name}").fetchone()[0]


# --------------------------------------------------------------------- fresh store


def test_fresh_store_under_parallax_home(parallax_home: Path) -> None:
    with SqliteLedgerStore() as store:
        assert store.root == parallax_home.absolute()
        assert store.path == parallax_home.absolute() / DB_FILENAME
        assert store.path.is_file()
        assert ids.is_id(store.store_id)
        assert store.contract_version == CONTRACT_VERSION
        assert {"task", "checkpoint", "handoff", "schema_meta"} <= tables(store.conn)
    stored = meta(parallax_home / DB_FILENAME)
    assert stored["contract_version"] == str(CONTRACT_VERSION)
    assert stored["store_id"] == store.store_id
    assert stored["created_at"].endswith("Z")


def test_cli_connection_settings() -> None:
    with SqliteLedgerStore(mode="cli") as store:
        assert pragma(store.conn, "journal_mode") == "wal"
        assert pragma(store.conn, "foreign_keys") == 1
        assert pragma(store.conn, "synchronous") == 1  # NORMAL
        assert pragma(store.conn, "busy_timeout") == 5000


def test_hook_connection_uses_short_busy_timeout() -> None:
    with SqliteLedgerStore(mode="hook") as store:
        assert pragma(store.conn, "busy_timeout") == 250


def test_schema_triggers_are_live() -> None:
    with SqliteLedgerStore() as store:
        names = {
            r[0] for r in store.conn.execute("SELECT name FROM sqlite_master WHERE type='trigger'")
        }
        assert {"checkpoint_immutable", "observation_immutable"} <= names
        assert {
            "card_revision_immutable",
            "evidence_immutable",
            "assumption_immutable",
            "anchor_immutable",
            "applicability_immutable",
            "card_delivery_immutable",
        } <= names


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")
def test_database_file_is_owner_only() -> None:
    with SqliteLedgerStore() as store:
        assert store.path.stat().st_mode & 0o077 == 0


# ------------------------------------------------------------------------- re-open


def test_reopen_keeps_identity_and_does_not_remigrate(parallax_home: Path) -> None:
    with SqliteLedgerStore() as first:
        store_id = first.store_id
    before = meta(parallax_home / DB_FILENAME)
    with SqliteLedgerStore() as second:
        assert second.store_id == store_id
    assert meta(parallax_home / DB_FILENAME) == before


def test_up_to_date_store_opens_while_lock_is_held(parallax_home: Path) -> None:
    SqliteLedgerStore().close()
    with FileLock(parallax_home / MIGRATION_LOCK_FILENAME, 100):
        SqliteLedgerStore(mode="hook").close()


def test_concurrent_first_opens_migrate_once(parallax_home: Path) -> None:
    results: list[str] = []
    errors: list[BaseException] = []
    barrier = threading.Barrier(8)
    lock = threading.Lock()

    def open_store() -> None:
        barrier.wait()
        try:
            with SqliteLedgerStore() as store, lock:
                results.append(store.store_id)
        except BaseException as exc:
            with lock:
                errors.append(exc)

    threads = [threading.Thread(target=open_store) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert errors == []
    assert len(set(results)) == 1
    assert len(meta(parallax_home / DB_FILENAME)) == 3


def test_close_is_idempotent() -> None:
    store = SqliteLedgerStore()
    store.close()
    store.close()
    with pytest.raises(StoreError, match="closed"):
        _ = store.conn


# ------------------------------------------------------------------ lock contention


def test_migration_waits_for_lock_then_gives_up(parallax_home: Path) -> None:
    parallax_home.mkdir(parents=True)
    with (
        FileLock(parallax_home / MIGRATION_LOCK_FILENAME, 100),
        pytest.raises(MigrationLockedError, match="250 ms"),
    ):
        SqliteLedgerStore(mode="hook")
    with sqlite3.connect(parallax_home / DB_FILENAME) as conn:
        assert tables(conn) == set()  # nothing half-applied
    with SqliteLedgerStore(mode="hook") as store:
        assert store.contract_version == CONTRACT_VERSION


def test_lock_excludes_another_process(parallax_home: Path) -> None:
    parallax_home.mkdir(parents=True)
    lock_path = parallax_home / MIGRATION_LOCK_FILENAME
    holder = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "import sys; from pathlib import Path; from parallax.store.lock import FileLock; "
            "l = FileLock(Path(sys.argv[1]), 5000); l.acquire(); print('locked', flush=True); "
            "sys.stdin.read(); l.release()",
            str(lock_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
    )
    try:
        assert holder.stdout is not None
        assert holder.stdout.readline().strip() == "locked"
        with pytest.raises(MigrationLockedError):
            FileLock(lock_path, 100).acquire()
    finally:
        assert holder.stdin is not None
        holder.stdin.close()
        holder.wait(timeout=10)
    with FileLock(lock_path, 1000) as lock:
        assert lock.held


def test_lock_is_released_when_holder_dies(parallax_home: Path) -> None:
    parallax_home.mkdir(parents=True)
    lock_path = parallax_home / MIGRATION_LOCK_FILENAME
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import os, sys; from pathlib import Path; from parallax.store.lock import FileLock; "
            "FileLock(Path(sys.argv[1]), 1000).acquire(); os._exit(3)",
            str(lock_path),
        ],
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        check=False,
        timeout=30,
    )
    with FileLock(lock_path, 1000) as lock:
        assert lock.held


# ------------------------------------------------------------------- old writers


def _set_version(path: Path, version: int) -> None:
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE schema_meta SET value = ? WHERE key = 'contract_version'", (version,))


def test_old_writer_is_refused(parallax_home: Path) -> None:
    SqliteLedgerStore().close()
    _set_version(parallax_home / DB_FILENAME, CONTRACT_VERSION + 1)
    with pytest.raises(IncompatibleStoreError, match="pip install -U parallax-ctx"):
        SqliteLedgerStore()


def test_old_client_may_open_newer_store_read_only(parallax_home: Path) -> None:
    with SqliteLedgerStore() as store:
        store_id = store.store_id
    _set_version(parallax_home / DB_FILENAME, CONTRACT_VERSION + 1)
    with SqliteLedgerStore(read_only=True) as ro:
        assert ro.contract_version == CONTRACT_VERSION + 1
        assert ro.store_id == store_id
        with pytest.raises(StoreError, match="read-only"):
            ro.ensure_writable()
        with pytest.raises(sqlite3.OperationalError):
            ro.conn.execute("INSERT INTO schema_meta VALUES ('x', 'y')")


def test_writer_rechecks_after_another_client_upgrades(parallax_home: Path) -> None:
    with SqliteLedgerStore() as store:
        store.ensure_writable()
        _set_version(parallax_home / DB_FILENAME, CONTRACT_VERSION + 1)
        with pytest.raises(IncompatibleStoreError):
            store.ensure_writable()


def test_read_only_needs_an_existing_store() -> None:
    with pytest.raises(StoreError, match="no Parallax store"):
        SqliteLedgerStore(read_only=True)


# --------------------------------------------------------------------- migrations


NEXT = CONTRACT_VERSION + 1  # a hypothetical migration after the current contract


def _next_loader(name: str) -> str:
    if name == "next_test.sql":
        return "CREATE TABLE next_thing (\n  id TEXT PRIMARY KEY\n);\n"
    return load_schema(name)


def test_later_migrations_apply_in_order(tmp_path: Path) -> None:
    db = tmp_path / DB_FILENAME
    conn = connect(db)
    first = migrate(conn, tmp_path / "lock")
    assert (first.from_version, first.to_version) == (0, CONTRACT_VERSION)
    plan = (*MIGRATIONS, Migration(NEXT, "next_test.sql"))
    second = migrate(conn, tmp_path / "lock", migrations=plan, loader=_next_loader)
    assert (second.from_version, second.to_version, second.store_id) == (
        CONTRACT_VERSION,
        NEXT,
        first.store_id,
    )
    assert "next_thing" in tables(conn)
    assert read_version(conn) == NEXT
    conn.close()


@pytest.mark.parametrize("version", [5, 6, 7])
def test_original_p6_store_upgrades_without_replaying_sync_sql(
    tmp_path: Path, version: int
) -> None:
    lock = tmp_path / MIGRATION_LOCK_FILENAME
    conn = connect(tmp_path / DB_FILENAME)
    old_sync_files = {
        "005_sync.sql": "010_sync.sql",
        "006_projection_cache_expiry.sql": "011_projection_cache_expiry.sql",
        "007_sync_intents.sql": "012_sync_intents.sql",
    }
    old_plan = MIGRATIONS[:4] + tuple(
        Migration(number, name) for number, name in enumerate(old_sync_files, start=5)
    )
    original = migrate(
        conn,
        lock,
        migrations=old_plan[:version],
        loader=lambda name: load_schema(old_sync_files.get(name, name)),
    )
    conn.execute(
        "INSERT INTO sync_state(scope,cursor,snapshot_watermark,access_generation) "
        "VALUES ('scope','cursor','watermark','generation')"
    )
    if version >= 6:
        conn.execute("UPDATE sync_state SET validated_at='validated'")
    conn.execute("INSERT INTO projection_cache VALUES ('scope','pub','rev','{}')")
    conn.execute("INSERT INTO outbox VALUES ('scope','op','expiry','{}')")
    if version == 7:
        conn.execute(
            "INSERT INTO sync_intent VALUES ('scope','op','repo','pub','submit','rev','pending',NULL,NULL)"
        )
    conn.close()

    with SqliteLedgerStore(tmp_path) as store:
        assert store.contract_version == CONTRACT_VERSION
        assert store.store_id == original.store_id
        assert store.conn.execute("SELECT * FROM sync_state").fetchall() == [
            ("scope", "cursor", "watermark", "generation", "validated" if version >= 6 else "")
        ]
        assert store.conn.execute("SELECT * FROM projection_cache").fetchall() == [
            ("scope", "pub", "rev", "{}")
        ]
        assert store.conn.execute("SELECT * FROM outbox").fetchall() == [
            ("scope", "op", "expiry", "{}", None, int(version == 7))
        ]
        assert store.conn.execute("SELECT operation_id,state FROM sync_intent").fetchall() == (
            [("op", "pending")] if version == 7 else []
        )
        assert {
            "distill_card_origin",
            "working_note",
            "understanding_revision",
            "transcript_source",
        } <= tables(store.conn)
        assert not store.conn.execute("PRAGMA foreign_key_check").fetchall()
        assert migrate(store.conn, lock).from_version == CONTRACT_VERSION


def _contents(path: Path) -> list[str]:
    """Every table definition and row, to show that a refused open wrote nothing."""
    conn = sqlite3.connect(path)
    try:
        return list(conn.iterdump())
    finally:
        conn.close()


@pytest.mark.parametrize(
    ("sync_files", "main_through"),
    [(1, 5), (2, 6), (3, 7), (1, 8), (1, 9)],
)
def test_mixed_migration_histories_are_refused_without_writes(
    tmp_path: Path, sync_files: int, main_through: int
) -> None:
    """An original p6 store that also received main's tables, as a main client left it."""
    conn = connect(tmp_path / DB_FILENAME)
    migrate(conn, tmp_path / MIGRATION_LOCK_FILENAME, migrations=MIGRATIONS[:4])
    sync = [m.name for m in MIGRATIONS[9 : 9 + sync_files]]
    # main's v6 client accepted a p6 v5 store and applied 006 onwards over it.
    main = [m.name for m in MIGRATIONS[4 if main_through == 5 else 5 : main_through]]
    for name in [*sync, *main]:
        for statement in split_statements(load_schema(name)):
            conn.execute(statement)
    version = max(4 + sync_files, main_through)
    conn.execute(
        "UPDATE schema_meta SET value=? WHERE key='contract_version'",
        (str(version),),
    )
    conn.execute("INSERT INTO outbox VALUES ('scope','op','expiry','{}')")
    conn.close()
    before = _contents(tmp_path / DB_FILENAME)

    with pytest.raises(IncompatibleStoreError, match="both colliding migration histories"):
        SqliteLedgerStore(tmp_path)
    assert _contents(tmp_path / DB_FILENAME) == before


def test_failed_migration_rolls_back_completely(tmp_path: Path) -> None:
    conn = connect(tmp_path / DB_FILENAME)
    migrate(conn, tmp_path / "lock")

    def broken(name: str) -> str:
        return "CREATE TABLE half_done (id TEXT);\nCREATE TABLE half_done (id TEXT);\n"

    plan = (*MIGRATIONS, Migration(NEXT, "next_broken.sql"))
    with pytest.raises(sqlite3.OperationalError):
        migrate(conn, tmp_path / "lock", migrations=plan, loader=broken)
    assert read_version(conn) == CONTRACT_VERSION
    assert "half_done" not in tables(conn)
    conn.close()


def test_migration_numbers_must_be_consecutive(tmp_path: Path) -> None:
    conn = connect(tmp_path / DB_FILENAME)
    with pytest.raises(ValueError, match="without gaps"):
        migrate(conn, tmp_path / "lock", migrations=(Migration(1, "a"), Migration(3, "c")))
    conn.close()


def test_foreign_database_is_reported_as_corrupt(parallax_home: Path) -> None:
    parallax_home.mkdir(parents=True)
    with sqlite3.connect(parallax_home / DB_FILENAME) as conn:
        conn.execute("CREATE TABLE something_else (x)")
    with pytest.raises(CorruptStoreError):
        SqliteLedgerStore()


def test_missing_version_is_reported_as_corrupt(parallax_home: Path) -> None:
    SqliteLedgerStore().close()
    with sqlite3.connect(parallax_home / DB_FILENAME) as conn:
        conn.execute("DELETE FROM schema_meta WHERE key = 'contract_version'")
    with pytest.raises(CorruptStoreError):
        SqliteLedgerStore()


def test_split_statements_keeps_trigger_bodies_whole() -> None:
    statements = split_statements(load_schema())
    triggers = [s for s in statements if s.startswith("CREATE TRIGGER")]
    assert len(triggers) == 2
    assert all(t.endswith("END;") for t in triggers)
    assert all(sqlite3.complete_statement(s) for s in statements)


def test_split_statements_rejects_truncated_script() -> None:
    with pytest.raises(ValueError, match="incomplete"):
        split_statements("CREATE TABLE a (x);\nCREATE TABLE b (")
    assert split_statements("CREATE TABLE a (x);\n-- trailing comment\n") == ["CREATE TABLE a (x);"]


# ------------------------------------------------------------- checkpoint ownership

_T = "2026-01-01T00:00:00.000Z"
_V1_ROWS = f"""
INSERT INTO repo_registration VALUES ('r', 's', '/r/.git', 'r', NULL, '{_T}');
INSERT INTO worktree VALUES ('w', 'r', '/r', 0, '{_T}');
INSERT INTO task VALUES ('t', 'r', 'goal', 'active', 0, 's1', 'c1', NULL, '{_T}');
INSERT INTO attempt VALUES ('a', 't', 1, 'initial', '{_T}');
INSERT INTO request_update VALUES ('t', 1, 'initial', 'goal', 'sha256:x', '{_T}');
INSERT INTO session VALUES ('s1', 't', 'a', 'fixture', '1', 'ref1', 'w', NULL, NULL, '{_T}', NULL);
INSERT INTO session_capture_state (session_id, coverage) VALUES ('s1', 'unknown');
INSERT INTO checkpoint VALUES ('c1', 's1', 1, NULL, NULL, 1, NULL, '[]', 'unknown', NULL, '{_T}');
"""


def _v1_store(home: Path) -> None:
    """A store written by contract v1 code: migration 1 only, one legacy checkpoint."""
    home.mkdir(parents=True)
    conn = connect(home / DB_FILENAME)
    assert migrate(conn, home / MIGRATION_LOCK_FILENAME, migrations=MIGRATIONS[:1]).to_version == 1
    conn.executescript(_V1_ROWS)
    conn.close()


def test_read_only_client_reads_unmigrated_v1_checkpoints_as_unattributed(
    parallax_home: Path,
) -> None:
    _v1_store(parallax_home)
    with SqliteLedgerStore(read_only=True) as ro:
        assert ro.contract_version == 1
        [legacy] = ro.checkpoints("s1")
    assert legacy.checkpoint_id == "c1"
    assert (legacy.holder_generation_at_commit, legacy.holder_session_id_at_commit) == (None, None)
    with connect(parallax_home / DB_FILENAME) as conn:
        assert read_version(conn) == 1  # reading never migrates


def test_v1_store_upgrades_once_and_keeps_legacy_rows_unknown(parallax_home: Path) -> None:
    _v1_store(parallax_home)
    with SqliteLedgerStore() as store:
        assert store.contract_version == CONTRACT_VERSION
        [legacy] = store.checkpoints("s1")
        assert (legacy.holder_generation_at_commit, legacy.holder_session_id_at_commit) == (
            None,
            None,
        )
        draft = replace(legacy, checkpoint_id="", holder_generation_at_commit=7)
        fresh = store.commit_checkpoint(draft)
        assert (fresh.holder_generation_at_commit, fresh.holder_session_id_at_commit) == (0, "s1")
        assert store.checkpoints("s1") == [legacy, fresh]
    with SqliteLedgerStore() as again:  # reopening does not rerun the migrations
        assert again.checkpoints("s1")[1] == fresh


def test_read_only_client_reads_new_ownership_after_live_upgrade(parallax_home: Path) -> None:
    _v1_store(parallax_home)
    with SqliteLedgerStore(read_only=True) as reader:
        [legacy] = reader.checkpoints("s1")
        with SqliteLedgerStore() as writer:
            fresh = writer.commit_checkpoint(replace(legacy, checkpoint_id=""))
        assert (fresh.holder_generation_at_commit, fresh.holder_session_id_at_commit) == (0, "s1")
        assert reader.checkpoints("s1") == [legacy, fresh]
