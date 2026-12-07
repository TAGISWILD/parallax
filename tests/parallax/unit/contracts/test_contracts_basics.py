from __future__ import annotations

import dataclasses
import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest

from parallax.contracts import CONTRACT_VERSION, clock, ids
from parallax.contracts.adapters import Adapter, CapabilityManifest
from parallax.contracts.cards import AssumptionRole
from parallax.contracts.digest import WITHHELD, sha256_hex, text_digest
from parallax.contracts.jobs import MAX_PAYLOAD_BYTES, HostedJob
from parallax.contracts.policy import DEFAULT_POLICY, CapturePolicy
from parallax.contracts.records import Area, Coverage, EntryStatus, EventKind, ObservedEntry
from parallax.contracts.schema import load_schema
from parallax.contracts.store import InMemoryLedgerStore, LedgerStore, weakest_coverage


def test_contract_version() -> None:
    assert CONTRACT_VERSION == 12


# ----------------------------------------------------------------------- clock


def test_now_is_utc_millisecond_iso(fake_clock: clock.FakeClock) -> None:
    assert clock.now() == "2026-01-01T00:00:00.000Z"
    assert clock.now() == "2026-01-01T00:00:00.001Z"
    fake_clock.advance(timedelta(hours=1))
    assert clock.now().startswith("2026-01-01T01:00:00")


def test_format_and_parse_round_trip() -> None:
    moment = datetime(2026, 12, 5, 10, 15, 30, 123456, tzinfo=timezone.utc)
    text = clock.format_time(moment)
    assert text == "2026-12-05T10:15:30.123Z"
    assert clock.parse_time(text) == moment.replace(microsecond=123000)


def test_format_converts_offsets_to_utc() -> None:
    ist = timezone(timedelta(hours=5, minutes=30))
    assert clock.format_time(datetime(2026, 1, 1, 5, 30, tzinfo=ist)) == "2026-01-01T00:00:00.000Z"


def test_naive_datetimes_are_rejected() -> None:
    with pytest.raises(ValueError):
        clock.format_time(datetime(2026, 1, 1))
    with pytest.raises(ValueError):
        clock.parse_time("2026-01-01T00:00:00.000")


def test_use_clock_restores_previous() -> None:
    outer = clock.now()
    with clock.use_clock(lambda: datetime(2030, 1, 1, tzinfo=timezone.utc)):
        assert clock.now() == "2030-01-01T00:00:00.000Z"
    assert clock.now() > outer


# ------------------------------------------------------------------------- ids


def test_ids_are_uuid7_and_monotonic() -> None:
    batch = [ids.new_id() for _ in range(5000)]
    assert all(ids.is_id(x) for x in batch)
    assert batch == sorted(batch)
    assert len(set(batch)) == len(batch)


def test_ids_are_unique_across_threads() -> None:
    out: list[str] = []
    lock = threading.Lock()

    def work() -> None:
        local = [ids.new_id() for _ in range(1000)]
        with lock:
            out.extend(local)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(set(out)) == 8000


def test_id_millis_and_validation() -> None:
    value = ids.new_id()
    assert abs(ids.id_millis(value) - datetime.now(timezone.utc).timestamp() * 1000) < 60_000
    assert not ids.is_id("not-an-id")
    assert not ids.is_id("00000000-0000-4000-8000-000000000000")  # UUIDv4
    with pytest.raises(ValueError):
        ids.id_millis("nope")


# ---------------------------------------------------------------------- digest


def test_text_digest() -> None:
    assert text_digest("abc") == sha256_hex("abc") == sha256_hex(b"abc")
    assert text_digest("abc").startswith("sha256:")
    assert text_digest(None) == WITHHELD


# ---------------------------------------------------------------------- schema


@pytest.fixture
def db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(load_schema())
    return conn


def test_schema_applies_to_empty_database(db: sqlite3.Connection) -> None:
    tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert tables == {
        "schema_meta",
        "repo_registration",
        "worktree",
        "task",
        "request_update",
        "attempt",
        "session",
        "captured_event",
        "session_capture_state",
        "capture_gap",
        "worktree_observation",
        "observed_entry",
        "checkpoint",
        "handoff",
    }


def _seed(db: sqlite3.Connection) -> None:
    t = "2026-01-01T00:00:00.000Z"
    db.executescript(
        f"""
        INSERT INTO repo_registration VALUES ('r','s','/r/.git','r',NULL,'{t}');
        INSERT INTO worktree VALUES ('w','r','/r',0,'{t}');
        INSERT INTO task VALUES ('t','r','goal','active',0,NULL,NULL,NULL,'{t}');
        INSERT INTO attempt VALUES ('a','t',1,'initial','{t}');
        INSERT INTO session VALUES ('s1','t','a','claude_code','1','ref1','w',NULL,NULL,'{t}',NULL);
        INSERT INTO session VALUES ('s2','t','a','codex','1','ref2','w',NULL,NULL,'{t}',NULL);
        INSERT INTO checkpoint VALUES ('c1','s1',1,NULL,NULL,1,NULL,'[]','unknown',NULL,'{t}');
        INSERT INTO worktree_observation VALUES ('o','w','{t}','{t}',NULL,NULL,NULL,NULL,'stable',0);
        """
    )


def test_schema_immutability_triggers(db: sqlite3.Connection) -> None:
    _seed(db)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute("UPDATE checkpoint SET coverage='contiguous' WHERE checkpoint_id='c1'")
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute("UPDATE worktree_observation SET stability='unstable'")


def test_schema_handoff_generation_backstop(db: sqlite3.Connection) -> None:
    _seed(db)
    t = "2026-01-01T00:00:00.000Z"
    db.execute(f"INSERT INTO handoff VALUES ('h1','t','s1','c1','c1',0,'s2',1,'{t}')")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(f"INSERT INTO handoff VALUES ('h2','t','s1','c1','c1',0,'s2',1,'{t}')")


def test_schema_event_dedupe_indexes(db: sqlite3.Connection) -> None:
    _seed(db)
    t = "2026-01-01T00:00:00.000Z"
    db.execute(
        f"INSERT INTO captured_event VALUES ('s1',1,'tool_completed','e1',NULL,'{t}','{{}}')"
    )
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            f"INSERT INTO captured_event VALUES ('s1',2,'tool_completed','e1',NULL,'{t}','{{}}')"
        )
    # events without identity are allowed to repeat
    db.execute(
        f"INSERT INTO captured_event VALUES ('s1',3,'tool_completed',NULL,NULL,'{t}','{{}}')"
    )
    db.execute(
        f"INSERT INTO captured_event VALUES ('s1',4,'tool_completed',NULL,NULL,'{t}','{{}}')"
    )


def test_schema_enforces_enums_and_entry_identity(db: sqlite3.Connection) -> None:
    _seed(db)
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("UPDATE task SET state='done'")
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO observed_entry VALUES ('o',1,NULL,NULL,'staged','included',NULL,NULL)"
        )


def test_unknown_schema_file() -> None:
    with pytest.raises(KeyError):
        load_schema("../secrets.sql")


# --------------------------------------------------------------------- records


def test_coverage_ordering() -> None:
    assert weakest_coverage(Coverage.CONTIGUOUS, Coverage.UNKNOWN) is Coverage.UNKNOWN
    assert weakest_coverage(Coverage.UNKNOWN, Coverage.KNOWN_LOSS) is Coverage.KNOWN_LOSS
    assert weakest_coverage(Coverage.CONTIGUOUS) is Coverage.CONTIGUOUS


def test_enum_values_are_strings() -> None:
    assert EventKind.TURN_FAILED.value == "turn_failed"
    assert isinstance(EventKind.TURN_FAILED, str)
    assert str(Coverage.KNOWN_LOSS) == "known_loss"
    assert AssumptionRole("required") is AssumptionRole.REQUIRED


def test_observed_entry_needs_path_or_token() -> None:
    with pytest.raises(ValueError):
        ObservedEntry(None, None, Area.STAGED, EntryStatus.INCLUDED, None, None)


def test_in_memory_store_satisfies_protocol() -> None:
    store: LedgerStore = InMemoryLedgerStore()
    assert store is not None


# ---------------------------------------------------------------------- policy


def test_default_policy_matches_contract() -> None:
    assert DEFAULT_POLICY.store_request_text is False
    assert ".env" in DEFAULT_POLICY.exclude_globs
    assert "target_path" in DEFAULT_POLICY.allowed_fields
    assert "prompt" not in DEFAULT_POLICY.allowed_fields


def test_policy_drops_unlisted_fields() -> None:
    fields = {"tool": "Bash", "command": "curl -H 'Authorization: x'", "exit_code": 0}
    assert DEFAULT_POLICY.allow_fields(fields) == {"tool": "Bash", "exit_code": 0}


def test_policy_validates_limits() -> None:
    with pytest.raises(ValueError):
        CapturePolicy(max_entry_bytes=0)
    with pytest.raises(ValueError):
        CapturePolicy(scan_budget_ms=-1)


# -------------------------------------------------------------------- adapters


def test_manifest_defaults_unknown_and_contiguity() -> None:
    manifest = CapabilityManifest(
        adapter="claude_code",
        version="1.0.0",
        events={EventKind.TOOL_COMPLETED: "yes"},
        session_identity="stable",
        event_ids="none",
        ordering="ordered",
        known_omissions=("edits made outside tool calls",),
        delivery={"session_start": "yes"},
        payload_limit=None,
        shutdown="unknown",
        fixtures=(),
    )
    assert manifest.supports(EventKind.TOOL_COMPLETED) == "yes"
    assert manifest.supports(EventKind.COMPACTING) == "unknown"
    assert manifest.can_be_contiguous is False
    assert dataclasses.replace(manifest, event_ids="offsets").can_be_contiguous


def test_adapter_protocol_is_runtime_checkable() -> None:
    class Dummy:
        name = "dummy"

        def manifest(self, version: str) -> CapabilityManifest | None:
            return None

        def detect_version(self, payload: object) -> str:
            return "unknown"

        def normalise(self, hook_name: str, payload: object) -> list[object]:
            return []

        def render_delivery(self, hook_name: str, text: str) -> str | None:
            return None

    assert isinstance(Dummy(), Adapter)


# ------------------------------------------------------------------------ jobs


def _job(payload: bytes, count: int | None = None) -> HostedJob:
    t = "2026-01-01T00:00:00.000Z"
    return HostedJob(
        "j", "p", 1, "s", (None, None), payload, len(payload) if count is None else count, t, t, 0
    )


def test_hosted_job_payload_bounds() -> None:
    assert _job(b"x" * MAX_PAYLOAD_BYTES).byte_count == MAX_PAYLOAD_BYTES
    with pytest.raises(ValueError):
        _job(b"x" * (MAX_PAYLOAD_BYTES + 1))
    with pytest.raises(ValueError):
        _job(b"abc", count=2)


def test_v2_migration_preserves_legacy_unknown_ownership(db: sqlite3.Connection) -> None:
    _seed(db)
    db.executescript(load_schema("002_checkpoint_ownership.sql"))
    assert db.execute(
        "SELECT holder_generation_at_commit, holder_session_id_at_commit FROM checkpoint"
    ).fetchone() == (None, None)
    with pytest.raises(sqlite3.IntegrityError, match="immutable"):
        db.execute(
            "UPDATE checkpoint SET holder_generation_at_commit=0, holder_session_id_at_commit='s1'"
        )


@pytest.mark.parametrize("generation,holder", [(None, "s1"), (0, None), (-1, "s1"), (1, "missing")])
def test_v2_schema_rejects_invalid_ownership(
    db: sqlite3.Connection, generation: int | None, holder: str | None
) -> None:
    _seed(db)
    db.executescript(load_schema("002_checkpoint_ownership.sql"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute(
            "INSERT INTO checkpoint SELECT 'c2',session_id,2,source_first,source_last,request_seq,plan_json,actions_json,coverage,observation_id,committed_at,?,? FROM checkpoint WHERE checkpoint_id='c1'",
            (generation, holder),
        )


def test_v2_schema_accepts_new_authoritative_ownership(db: sqlite3.Connection) -> None:
    _seed(db)
    db.executescript(load_schema("002_checkpoint_ownership.sql"))
    db.execute(
        "INSERT INTO checkpoint SELECT 'c2',session_id,2,source_first,source_last,request_seq,plan_json,actions_json,coverage,observation_id,committed_at,1,'s2' FROM checkpoint WHERE checkpoint_id='c1'"
    )
    assert db.execute(
        "SELECT holder_session_id_at_commit FROM checkpoint WHERE checkpoint_id='c2'"
    ).fetchone() == ("s2",)
