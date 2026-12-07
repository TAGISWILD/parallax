from __future__ import annotations

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from parallax.contracts import CONTRACT_VERSION
from parallax.store.errors import IncompatibleStoreError
from parallax.store.migrate import MIGRATIONS, check_writable, migrate
from parallax.store.sqlite import SqliteLedgerStore


@pytest.mark.parametrize(
    "change",
    [
        "source_session_id",
        "checkpoint_id",
        "source_deletion_generation",
        "paired_source",
        "provider",
        "consent_generation",
    ],
)
def test_job_admission_binding_cannot_be_reassigned_after_insertion(
    tmp_path: Path, change: str
) -> None:
    from parallax.contracts import clock
    from parallax.contracts.store import ConflictError
    from tests.parallax.unit.handoff.test_packet_render import make_world

    with SqliteLedgerStore(tmp_path / "store") as ledger:
        world = make_world(ledger)
        cp = world.selection.selected_checkpoint
        source = ledger.session(cp.session_id)
        successor = ledger.open_session(
            source.task_id, "fixture", "1", "other", source.worktree_id, None, None
        )
        other_cp = ledger.commit_checkpoint(
            replace(cp, checkpoint_id="", session_id=successor.session_id, seq=0)
        )
        with ledger.write_transaction() as c:
            c.execute(
                "INSERT INTO consent_generation VALUES ('fixture',1,?,NULL,'[]')", (clock.now(),)
            )
            c.execute(
                "INSERT INTO hosted_job VALUES ('job','fixture',1,?,?,0,?,?,?,'queued',0)",
                (cp.session_id, cp.checkpoint_id, b"{}", clock.now(), clock.now()),
            )
        with ledger.write_transaction() as c:
            assert c.execute("PRAGMA foreign_keys").fetchone() == (1,)
            c.execute(
                "INSERT INTO consent_generation VALUES ('other',1,?,NULL,'[]')", (clock.now(),)
            )
            c.execute(
                "UPDATE consent_generation SET withdrawn_at=? WHERE provider='fixture'",
                (clock.now(),),
            )
            c.execute(
                "INSERT INTO consent_generation VALUES ('fixture',2,?,NULL,'[]')", (clock.now(),)
            )
        assignments = {
            "provider": ("provider=?", ("other",)),
            "consent_generation": ("consent_generation=?", (2,)),
            "source_session_id": ("source_session_id=?", (successor.session_id,)),
            "checkpoint_id": ("checkpoint_id=?", (other_cp.checkpoint_id,)),
            "source_deletion_generation": ("source_deletion_generation=?", (1,)),
            "paired_source": (
                "source_session_id=?,checkpoint_id=?",
                (successor.session_id, other_cp.checkpoint_id),
            ),
        }
        sql, values = assignments[change]
        with pytest.raises(ConflictError), ledger.write_transaction() as c:
            c.execute(f"UPDATE hosted_job SET {sql} WHERE job_id='job'", values)
        with ledger.read_connection() as c:
            assert c.execute("SELECT provider,consent_generation FROM hosted_job").fetchone() == (
                "fixture",
                1,
            )
        with ledger.write_transaction() as c:
            # Ordinary lifecycle updates and idempotent source assignments remain valid.
            c.execute(
                "UPDATE hosted_job SET state='discarded',payload=X'',attempts=1,provider=provider,consent_generation=consent_generation,source_session_id=source_session_id WHERE job_id='job'"
            )
            assert c.execute(
                "SELECT source_session_id,checkpoint_id,source_deletion_generation,state,length(payload),attempts FROM hosted_job"
            ).fetchone() == (cp.session_id, cp.checkpoint_id, 0, "discarded", 0, 1)


def test_loss_markers_reject_free_form_reasons_on_insert_and_update(tmp_path: Path) -> None:
    from parallax.contracts import clock
    from parallax.contracts.store import ConflictError

    reasons = (
        "no_consent",
        "source_suppressed",
        "capture_time_unavailable",
        "expired_at_admission",
        "queue_full",
        "minimisation_failed",
    )
    with SqliteLedgerStore(tmp_path / "store") as ledger:
        with ledger.write_transaction() as c:
            for index, reason in enumerate(reasons):
                c.execute(
                    "INSERT INTO job_loss_marker VALUES (?,?,?,?,?,?)",
                    (f"marker-{index}", "fixture", "session", 1, reason, clock.now()),
                )
        for reason in ("rejected private content: synthetic canary", "queued"):
            with pytest.raises(ConflictError), ledger.write_transaction() as c:
                c.execute(
                    "INSERT INTO job_loss_marker VALUES ('invalid','fixture','session',1,?,?)",
                    (reason, clock.now()),
                )
            with pytest.raises(ConflictError), ledger.write_transaction() as c:
                c.execute(
                    "UPDATE job_loss_marker SET reason=? WHERE marker_id='marker-0'", (reason,)
                )
        with ledger.read_connection() as c:
            assert {r[0] for r in c.execute("SELECT reason FROM job_loss_marker")} == set(reasons)


def test_v3_upgrade_once_and_old_writer_fence(tmp_path: Path) -> None:
    from parallax.store.limits import DB_FILENAME

    root = tmp_path / "store"
    root.mkdir(mode=0o700)
    conn = sqlite3.connect(root / DB_FILENAME, isolation_level=None)
    assert migrate(conn, root / "migrate.lock", migrations=MIGRATIONS[:3]).to_version == 3
    conn.close()
    with SqliteLedgerStore(root) as store:
        assert store.contract_version == CONTRACT_VERSION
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
        assert store.contract_version == CONTRACT_VERSION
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
