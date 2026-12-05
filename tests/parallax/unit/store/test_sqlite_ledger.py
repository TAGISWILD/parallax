"""P1 S02/S03: SQLite-specific behaviour beyond the shared contract suite."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from parallax.contracts import ids
from parallax.contracts.records import (
    CapturedEvent,
    Checkpoint,
    Coverage,
    EventKind,
    TakeoverRequest,
)
from parallax.store.errors import StoreError, StoreFullError
from parallax.store.sqlite import SqliteLedgerStore

REPO_ROOT = Path(__file__).resolve().parents[4]

T0 = "2026-01-01T00:00:00.000Z"


def draft(session_id: str) -> Checkpoint:
    return Checkpoint("", session_id, 0, None, None, 1, None, (), Coverage.CONTIGUOUS, None, "")


@pytest.fixture
def seeded(tmp_path: Path) -> tuple[Path, dict[str, str]]:
    root = tmp_path / "store"
    with SqliteLedgerStore(root) as store:
        repo = store.register_repo("/r/.git", "r")
        wt = store.register_worktree(repo.repo_id, "/r", shared_mode=False)
        task, _ = store.start_task(repo.repo_id, "goal")
        a = store.open_session(
            task.task_id, "claude_code", "2.0.0", "a", wt.worktree_id, None, None
        )
        racers = [
            store.open_session(
                task.task_id, "codex", "0.162.0", f"r{i}", wt.worktree_id, None, None
            )
            for i in range(6)
        ]
        cp = store.commit_checkpoint(draft(a.session_id))
    info = {
        "task": task.task_id,
        "source": a.session_id,
        "checkpoint": cp.checkpoint_id,
        "racers": json.dumps([r.session_id for r in racers]),
        "worktree": wt.worktree_id,
    }
    return root, info


RACER = """
import json, sys, time
from pathlib import Path
from parallax.contracts.records import TakeoverRequest
from parallax.store.sqlite import SqliteLedgerStore
root, go, task, source, cp, successor = sys.argv[1:7]
store = SqliteLedgerStore(Path(root))
while not Path(go).exists():
    time.sleep(0.001)
result = store.take_over(TakeoverRequest(task, source, cp, cp, 0, successor, cp))
print(json.dumps({"ok": result.ok, "reason": result.reason}))
"""


def test_two_process_takeover_race_has_one_winner(
    seeded: tuple[Path, dict[str, str]], tmp_path: Path
) -> None:
    root, info = seeded
    go = tmp_path / "go"
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT)}
    procs = [
        subprocess.Popen(
            [
                sys.executable,
                "-c",
                RACER,
                str(root),
                str(go),
                info["task"],
                info["source"],
                info["checkpoint"],
                successor,
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        for successor in json.loads(info["racers"])
    ]
    time.sleep(1.0)  # let every child open the store and start polling
    go.write_text("go")
    outputs = []
    for proc in procs:
        out, err = proc.communicate(timeout=60)
        assert proc.returncode == 0, err
        outputs.append(json.loads(out))
    assert sorted(o["ok"] for o in outputs) == [False] * 5 + [True]
    assert {o["reason"] for o in outputs if not o["ok"]} == {"generation_changed"}
    with SqliteLedgerStore(root) as store:
        assert len(store.handoffs(info["task"])) == 1
        assert store.task(info["task"]).holder_generation == 1


def test_records_survive_reopen(seeded: tuple[Path, dict[str, str]]) -> None:
    root, info = seeded
    with SqliteLedgerStore(root) as store:
        store.ingest(
            CapturedEvent(
                info["source"],
                EventKind.FILE_EDITED,
                "e1",
                None,
                T0,
                {"tool": "Edit", "exit_code": 0, "rate_limited": False},
            )
        )
        result = store.take_over(
            TakeoverRequest(
                info["task"],
                info["source"],
                info["checkpoint"],
                info["checkpoint"],
                0,
                json.loads(info["racers"])[0],
                info["checkpoint"],
            )
        )
        assert result.ok
    with SqliteLedgerStore(root) as store:
        [event] = store.events(info["source"])
        assert dict(event.fields) == {"tool": "Edit", "exit_code": 0, "rate_limited": False}
        assert store.handoffs(info["task"]) == [result.handoff]
        assert store.task(info["task"]).store_id == store.store_id


def test_immutability_is_enforced_by_the_database(seeded: tuple[Path, dict[str, str]]) -> None:
    root, _ = seeded
    with SqliteLedgerStore(root) as store, pytest.raises(sqlite3.IntegrityError, match="immutable"):
        store.conn.execute("UPDATE checkpoint SET coverage = 'contiguous'")


def test_refresh_worktree_records_new_path(seeded: tuple[Path, dict[str, str]]) -> None:
    root, info = seeded
    with SqliteLedgerStore(root) as store:
        moved = store.refresh_worktree(info["worktree"], "/moved/r")
        assert moved.last_seen_path == "/moved/r" and moved.shared_mode is False
        shared = store.refresh_worktree(info["worktree"], "/moved/r", shared_mode=True)
        assert store.worktree(info["worktree"]) == shared


def test_field_types_are_checked_before_writing(seeded: tuple[Path, dict[str, str]]) -> None:
    root, info = seeded
    with SqliteLedgerStore(root) as store, pytest.raises(TypeError):
        store.ingest(
            CapturedEvent(info["source"], EventKind.TOOL_COMPLETED, None, None, T0, {"x": [1]})  # type: ignore[dict-item]
        )


def test_disk_full_is_reported_and_writes_nothing(seeded: tuple[Path, dict[str, str]]) -> None:
    root, info = seeded
    with SqliteLedgerStore(root) as store:
        before = len(store.events(info["source"]))
        pages = store.conn.execute("PRAGMA page_count").fetchone()[0]
        store.conn.execute(f"PRAGMA max_page_count = {pages}")
        big = "x" * 200_000
        with pytest.raises(StoreFullError):
            for n in range(50):
                store.ingest(
                    CapturedEvent(
                        info["source"], EventKind.TOOL_COMPLETED, f"big{n}", None, T0, {"tool": big}
                    )
                )
        assert not store.conn.in_transaction
        assert len(store.events(info["source"])) >= before


def test_read_only_store_refuses_writes(seeded: tuple[Path, dict[str, str]]) -> None:
    root, info = seeded
    with SqliteLedgerStore(root, read_only=True) as store:
        assert store.task(info["task"]).initial_goal == "goal"
        with pytest.raises(StoreError, match="read-only"):
            store.start_task(store.task(info["task"]).repo_id, "x")


def test_ids_are_uuid7(seeded: tuple[Path, dict[str, str]]) -> None:
    _, info = seeded
    assert ids.is_id(info["task"]) and ids.is_id(info["checkpoint"])


def test_v1_store_upgrades_and_legacy_ownership_stays_unknown(tmp_path: Path) -> None:
    from parallax.store.connect import connect
    from parallax.store.migrate import MIGRATIONS, migrate

    root = tmp_path / "old"
    root.mkdir()
    conn = connect(root / "ledger.db")
    migrate(conn, root / "migrate.lock", migrations=MIGRATIONS[:1])  # a v1 store
    t = T0
    conn.executescript(
        f"""
        INSERT INTO repo_registration VALUES ('r','s','/r/.git','r',NULL,'{t}');
        INSERT INTO worktree VALUES ('w','r','/r',0,'{t}');
        INSERT INTO task VALUES ('t','r','goal','active',0,'s1','c1',NULL,'{t}');
        INSERT INTO attempt VALUES ('a','t',1,'initial','{t}');
        INSERT INTO request_update VALUES ('t',1,'initial','goal','d','{t}');
        INSERT INTO session VALUES ('s1','t','a','claude_code','2','ref','w',NULL,NULL,'{t}',NULL);
        INSERT INTO session_capture_state (session_id, coverage) VALUES ('s1','unknown');
        INSERT INTO checkpoint VALUES ('c1','s1',1,NULL,NULL,1,NULL,'[]','unknown',NULL,'{t}');
        """
    )
    conn.close()
    with SqliteLedgerStore(root) as store:
        assert store.contract_version == len(MIGRATIONS)
        [legacy] = store.checkpoints("s1")
        assert legacy.holder_generation_at_commit is None
        assert legacy.holder_session_id_at_commit is None  # never backfilled
        new = store.commit_checkpoint(draft("s1"))
        assert (new.holder_generation_at_commit, new.holder_session_id_at_commit) == (0, "s1")
        assert store.checkpoints("s1")[1] == new
