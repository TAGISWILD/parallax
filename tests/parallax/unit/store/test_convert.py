"""Copy-only conversion of populated, frozen experimental stores; never real app data."""

from __future__ import annotations

import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from parallax.contracts import CONTRACT_VERSION, ids
from parallax.contracts.understanding import WITHHELD_MARK
from parallax.installer import load_capture_consent, load_consent
from parallax.store import convert as converter
from parallax.store.errors import IncompatibleStoreError
from parallax.store.migrate import (
    MIGRATIONS,
    migrate,
    read_store_id,
    read_version,
    split_statements,
)
from parallax.store.sqlite import SqliteLedgerStore
from parallax.understanding.capture import TOOL_ACTIVITY, TranscriptCapture


def private_file(path: Path, data: bytes) -> None:
    path.write_bytes(data)
    path.chmod(0o600)


def historical(tmp_path: Path, version: int = 7) -> tuple[Path, dict[str, str]]:
    tmp_path.chmod(0o700)
    root = tmp_path / "old"
    root.mkdir(mode=0o700)
    keys = {
        name: ids.new_id()
        for name in (
            "store",
            "repo",
            "tree",
            "task",
            "attempt",
            "session",
            "cp1",
            "cp2",
            "u1",
            "u2",
        )
    }
    with closing(sqlite3.connect(root / "ledger.db", isolation_level=None)) as db:
        migrate(db, root / "migrate.lock", migrations=MIGRATIONS[:5])
        fixtures = Path(__file__).parents[2] / "fixtures/migrations"
        for name in ["006_understanding_pr22_legacy.sql"] + (
            ["007_transcripts_pr22_legacy.sql"] if version == 7 else []
        ):
            for statement in split_statements((fixtures / name).read_text()):
                db.execute(statement)
        db.execute("DELETE FROM schema_meta")
        db.executemany(
            "INSERT INTO schema_meta VALUES (?,?)",
            [
                ("store_id", keys["store"]),
                ("contract_version", str(version)),
                ("created_at", "original"),
            ],
        )
        db.execute(
            "INSERT INTO repo_registration VALUES (?,?,?,'fixture',NULL,'now')",
            (keys["repo"], keys["store"], "/fixture/.git"),
        )
        db.execute(
            "INSERT INTO worktree VALUES (?,?,'/fixture',0,'now')", (keys["tree"], keys["repo"])
        )
        db.execute(
            "INSERT INTO task(task_id,repo_id,initial_goal,state,holder_session_id,created_at) VALUES (?,?,'fixture','active',?,'now')",
            (keys["task"], keys["repo"], keys["session"]),
        )
        db.execute(
            "INSERT INTO attempt VALUES (?,?,1,'initial','now')",
            (keys["attempt"], keys["task"]),
        )
        db.execute(
            "INSERT INTO session(session_id,task_id,attempt_id,adapter,adapter_version,worktree_id,started_at) VALUES (?,?,?,'codex','v1',?,'now')",
            (keys["session"], keys["task"], keys["attempt"], keys["tree"]),
        )
        for n in (1, 2):
            db.execute(
                "INSERT INTO checkpoint(checkpoint_id,session_id,seq,request_seq,actions_json,coverage,committed_at,holder_generation_at_commit,holder_session_id_at_commit) VALUES (?,?,?,1,'[]','contiguous','now',0,?)",
                (keys[f"cp{n}"], keys["session"], n, keys["session"]),
            )
            db.execute(
                "INSERT INTO understanding_revision VALUES (?,?,?,?,?,'fixture',?,1,0,?,NULL,NULL,?,'[]',?,'now',?)",
                (
                    keys[f"u{n}"],
                    keys["task"],
                    n,
                    None if n == 1 else keys["u1"],
                    keys["session"],
                    keys[f"cp{n}"],
                    keys["tree"],
                    '{"goal":"saved discovery"}' if n == 1 else None,
                    "sha256:" + "a" * 64,
                    None if n == 1 else "withdrawn",
                ),
            )
        if version == 7:
            db.execute(
                "INSERT INTO transcript_source VALUES (?,'/private/original-log','codex',4,'linked','updated')",
                (keys["session"],),
            )
            for line, kind, text in [
                (0, "user", "continue"),
                (1, "reasoning_summary", "saved hypothesis"),
                (2, "tool_call", "cat .env"),
                (3, "tool_result", "STRIPE_KEY=sk_live_fixture"),
            ]:
                db.execute(
                    "INSERT INTO transcript_entry VALUES (?,?,0,'at',?,?,?,0,0,'captured')",
                    (keys["session"], line, kind, "Bash secret" if line == 2 else None, text),
                )
        db.execute("UPDATE task SET holder_generation=1,holder_session_id=NULL")
    (root / "ledger.db").chmod(0o600)
    private_file(
        root / "understanding-consent.toml",
        b'[understanding_sharing]\nadapters=["codex"]\n[transcript_capture]\nadapters=["codex"]\n',
    )
    private_file(root / "delivery.toml", b"version = 1\n")
    (root / "delivery").mkdir(mode=0o700)
    private_file(root / "delivery/receipts.jsonl", b'{"fixture":true}\n')
    (root / "backups").mkdir(mode=0o700)
    private_file(root / "backups/old-secret", b"not copied")
    return root, keys


@pytest.mark.parametrize("version", [6, 7])
def test_populated_conversion_preserves_identity_and_sanitises(
    tmp_path: Path, version: int
) -> None:
    source, keys = historical(tmp_path, version)
    original = (source / "ledger.db").read_bytes()
    destination = tmp_path / "new"
    report = converter.convert(source, destination)
    assert (source / "ledger.db").read_bytes() == original
    assert not (destination / "backups").exists()
    assert not (destination / converter.INCOMPLETE).exists()
    assert report["clients_switched"] is False
    assert report["to_version"] == CONTRACT_VERSION
    assert load_consent(source) == load_consent(destination) == {"codex"}
    assert load_capture_consent(source) == load_capture_consent(destination) == {"codex"}
    assert (destination / "delivery/receipts.jsonl").read_bytes() == (
        source / "delivery/receipts.jsonl"
    ).read_bytes()
    with SqliteLedgerStore(destination) as current:
        assert read_version(current.conn) == CONTRACT_VERSION
        assert read_store_id(current.conn) == keys["store"]
        assert current.conn.execute(
            "SELECT understanding_id,parent_id,content_json,withdrawn_at FROM understanding_revision ORDER BY revision_no"
        ).fetchall() == [
            (keys["u1"], None, '{"goal":"saved discovery"}', None),
            (keys["u2"], keys["u1"], None, "withdrawn"),
        ]
        assert current.conn.execute(
            "SELECT checkpoint_id FROM checkpoint ORDER BY seq"
        ).fetchall() == [(keys["cp1"],), (keys["cp2"],)]
        assert not current.conn.execute("PRAGMA foreign_key_check").fetchall()
        if version == 7:
            assert current.conn.execute(
                "SELECT start_line,next_line,file_identity,prefix_bytes,prefix_sha256 FROM transcript_source"
            ).fetchone() == (0, 4, None, None, None)
            assert current.conn.execute(
                'SELECT text,tool,withheld FROM transcript_entry WHERE kind="tool_call"'
            ).fetchone() == (TOOL_ACTIVITY, "tool", 0)
            assert current.conn.execute(
                'SELECT text,withheld FROM transcript_entry WHERE kind="tool_result"'
            ).fetchone() == (WITHHELD_MARK, 1)
            capture = TranscriptCapture(current, tmp_path)
            assert capture.entries([keys["session"]]) == []
            assert capture.entries([keys["session"]], query="saved") == []
            assert b"STRIPE_KEY" not in (destination / "ledger.db").read_bytes()
            assert current.conn.execute(
                "SELECT line,at,captured_at FROM transcript_entry ORDER BY line"
            ).fetchall() == [(n, "at", "captured") for n in range(4)]
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            current.conn.execute('UPDATE understanding_revision SET author="changed"')
        with pytest.raises(sqlite3.IntegrityError, match="withdrawn"):
            current.conn.execute("DELETE FROM understanding_revision")


@pytest.mark.parametrize("mutation", ["extra", "trigger", "check", "version"])
def test_unknown_lineage_refused(tmp_path: Path, mutation: str) -> None:
    source, _ = historical(tmp_path)
    with sqlite3.connect(source / "ledger.db") as db:
        if mutation == "extra":
            db.execute("CREATE TABLE surprise(x)")
        elif mutation == "trigger":
            db.execute("DROP TRIGGER understanding_immutable")
        elif mutation == "check":
            db.execute("ALTER TABLE transcript_entry ADD COLUMN surprise TEXT")
        else:
            db.execute("UPDATE schema_meta SET value='9' WHERE key='contract_version'")
    original = (source / "ledger.db").read_bytes()
    with pytest.raises(ValueError):
        converter.convert(source, tmp_path / "new")
    assert not (tmp_path / "new").exists()
    assert (source / "ledger.db").read_bytes() == original


def test_atomic_publish_never_overwrites_even_empty_directory(tmp_path: Path) -> None:
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "payload").write_text("value")
    with pytest.raises(FileExistsError):
        converter._publish(a, b)
    assert list(b.iterdir()) == []
    assert (a / "payload").exists()


@pytest.mark.parametrize("failure", ["publish", "aux", "write"])
def test_failed_conversion_is_unpublished_and_staging_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    source, _ = historical(tmp_path)
    original = (source / "ledger.db").read_bytes()
    if failure == "publish":

        def fail(*args: Any) -> None:
            raise OSError("publication failed")

        monkeypatch.setattr(converter, "_publish", fail)
    else:
        original_sanitise = converter._sanitise_tools

        def changed(db: sqlite3.Connection) -> int:
            if failure == "aux":
                private_file(source / "delivery.toml", b"version=2\n")
            else:
                with sqlite3.connect(source / "ledger.db") as writer:
                    writer.execute("INSERT INTO schema_meta VALUES ('concurrent','write')")
            return original_sanitise(db)

        monkeypatch.setattr(converter, "_sanitise_tools", changed)
    with pytest.raises((ValueError, OSError)):
        converter.convert(source, tmp_path / "new")
    assert not (tmp_path / "new").exists()
    if failure != "write":
        assert (source / "ledger.db").read_bytes() == original
    assert not list(tmp_path.glob(".parallax-conversion-*"))


@pytest.mark.parametrize(
    "kind", ["existing", "symlink", "hardlink", "cloud", "private", "aux-link"]
)
def test_unsafe_paths_refused(tmp_path: Path, kind: str) -> None:
    source, _ = historical(tmp_path)
    destination = tmp_path / "new"
    if kind == "existing":
        destination.mkdir()
    elif kind == "symlink":
        try:
            destination.symlink_to(source, target_is_directory=True)
        except OSError:
            pytest.skip("symlinks unavailable")
    elif kind == "hardlink":
        (source / "extra-link").hardlink_to(source / "ledger.db")
    elif kind == "cloud":
        (tmp_path / "Dropbox").mkdir(mode=0o700)
        destination = tmp_path / "Dropbox/new"
    elif kind == "private":
        if sys.platform == "win32":
            pytest.skip("POSIX permissions")
        source.chmod(0o755)
    elif kind == "aux-link":
        (source / "delivery.toml").unlink()
        try:
            (source / "delivery.toml").symlink_to(source / "understanding-consent.toml")
        except OSError:
            pytest.skip("symlinks unavailable")
    with pytest.raises(ValueError):
        converter.convert(source, destination)


def test_online_snapshot_includes_committed_wal(tmp_path: Path) -> None:
    source, keys = historical(tmp_path)
    with closing(sqlite3.connect(source / "ledger.db", isolation_level=None)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        writer.execute("INSERT INTO schema_meta VALUES ('wal_only','retained')")
        # Keep the connection open so the committed row is still in WAL.
        for suffix in ("-wal", "-shm"):
            (source / ("ledger.db" + suffix)).chmod(0o600)
        original = (source / "ledger.db").read_bytes()
        converter.convert(source, tmp_path / "new")
        assert (source / "ledger.db").read_bytes() == original
        with SqliteLedgerStore(tmp_path / "new") as current:
            assert read_store_id(current.conn) == keys["store"]
            assert (
                current.conn.execute(
                    "SELECT value FROM schema_meta WHERE key='wal_only'"
                ).fetchone()[0]
                == "retained"
            )


def test_copy_keeps_malformed_consent_fail_closed(tmp_path: Path) -> None:
    source, _ = historical(tmp_path)
    private_file(source / "understanding-consent.toml", b"not valid toml: [")
    converter.convert(source, tmp_path / "new")
    assert load_consent(tmp_path / "new") == set()
    assert load_capture_consent(tmp_path / "new") == set()


def test_current_version_not_accepted_as_experimental(tmp_path: Path) -> None:
    source = tmp_path / "current"
    tmp_path.chmod(0o700)
    with SqliteLedgerStore(source):
        pass
    with pytest.raises(ValueError, match="known experimental"):
        converter.convert(source, tmp_path / "new")


def test_failure_before_sanitisation_removes_raw_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source, _ = historical(tmp_path)
    original = (source / "ledger.db").read_bytes()

    def fail(*args: Any) -> None:
        raise ValueError("simulated failure before sanitisation")

    monkeypatch.setattr(converter, "_rebuild_understanding", fail)
    with pytest.raises(ValueError, match="before sanitisation"):
        converter.convert(source, tmp_path / "new")
    assert not list(tmp_path.glob(".parallax-conversion-*"))
    assert not (tmp_path / "new").exists()
    assert (source / "ledger.db").read_bytes() == original


def test_interrupted_staging_is_not_openable(tmp_path: Path) -> None:
    staging = tmp_path / ".parallax-conversion-interrupted"
    staging.mkdir(mode=0o700)
    private_file(staging / converter.INCOMPLETE, b"interrupted snapshot")
    with pytest.raises(IncompatibleStoreError, match="incomplete"):
        SqliteLedgerStore(staging)
