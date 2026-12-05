from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from parallax.store.errors import IncompatibleStoreError
from parallax.store.migrate import MIGRATIONS, check_writable, migrate
from parallax.store.sqlite import SqliteLedgerStore


def test_v3_upgrade_once_and_old_writer_fence(tmp_path: Path) -> None:
    from parallax.store.limits import DB_FILENAME

    root = tmp_path / "store"
    root.mkdir(mode=0o700)
    conn = sqlite3.connect(root / DB_FILENAME, isolation_level=None)
    assert migrate(conn, root / "migrate.lock", migrations=MIGRATIONS[:3]).to_version == 3
    conn.close()
    with SqliteLedgerStore(root) as store:
        assert store.contract_version == 4
        with store.read_connection() as c:
            names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert {
            "consent_generation",
            "hosted_job",
            "distill_cursor",
            "dispatch_attempt",
            "distill_draft",
        } <= names
    with SqliteLedgerStore(root) as store:
        assert store.contract_version == 4
    with pytest.raises(IncompatibleStoreError):
        check_writable(4, 3)


def test_schema_rejects_text_payload_byte_bound_bypass_and_two_active_consents(
    tmp_path: Path,
) -> None:
    from parallax.contracts import clock
    from parallax.contracts.store import ConflictError
    from tests.parallax.unit.handoff.test_packet_render import make_world

    with SqliteLedgerStore(tmp_path / "store") as ledger:
        w = make_world(ledger)
        with ledger.write_transaction() as c:
            c.execute(
                "INSERT INTO consent_generation VALUES ('fixture',1,?,NULL,'[\"results\"]')",
                (clock.now(),),
            )
        cp = w.selection.selected_checkpoint
        with pytest.raises(ConflictError), ledger.write_transaction() as c:
            c.execute(
                "INSERT INTO consent_generation VALUES ('fixture',2,?,NULL,'[]')", (clock.now(),)
            )
        with pytest.raises(ConflictError), ledger.write_transaction() as c:
            c.execute(
                "INSERT INTO hosted_job VALUES (?,?,?,?,?,?,?,?,?,?,0)",
                (
                    "job",
                    "fixture",
                    1,
                    cp.session_id,
                    cp.checkpoint_id,
                    0,
                    "unicode-text-not-blob",
                    clock.now(),
                    clock.now(),
                    "queued",
                ),
            )
