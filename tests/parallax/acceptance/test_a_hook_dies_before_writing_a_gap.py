"""v5 §11 · A · Hook dies before writing a gap.

Required observation: completeness is unknown unless another durable signal proves
loss; no false complete label.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from parallax.capture import completeness
from parallax.capture.ingest import ingest_hook
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import CapturedEvent, Coverage, EventKind
from parallax.contracts.store import InMemoryLedgerStore
from parallax.store.errors import StoreFullError
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.acceptance.conftest import Capture

REPO_ROOT = Path(__file__).resolve().parents[3]

KILLED_MID_WRITE = """
import os, sys
from pathlib import Path
from parallax.store.sqlite import SqliteLedgerStore
store = SqliteLedgerStore(Path(sys.argv[1]), mode="hook")
conn = store.conn
conn.execute("BEGIN IMMEDIATE")
conn.execute(
    "INSERT INTO captured_event VALUES (?, 99, 'tool_completed', NULL, NULL, 't', '{}')",
    (sys.argv[2],),
)
os._exit(9)  # the hook process dies: no commit, no gap, no marker
"""


def _session(capture: Capture) -> str:
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        return session.session_id


def test_hook_killed_mid_write_leaves_unknown_never_complete(capture: Capture) -> None:
    capture.hook("SessionStart")
    sid = _session(capture)
    proc = subprocess.run(
        [sys.executable, "-c", KILLED_MID_WRITE, str(capture.root), sid],
        env={**os.environ, "PYTHONPATH": str(REPO_ROOT)},
        timeout=60,
        check=False,
    )
    assert proc.returncode == 9
    capture.hook("Stop")  # the store recovers and keeps working
    with capture.store() as store:
        events = store.events(sid)
        assert [e.kind for e in events] == [EventKind.SESSION_STARTED, EventKind.TURN_STOPPED]
        assert store.gaps(sid) == []  # nothing proves the loss...
        coverage, _, _ = store.coverage(sid)
        assert coverage is Coverage.UNKNOWN  # ...so completeness stays unknown
        assert all(c.coverage is not Coverage.CONTIGUOUS for c in store.checkpoints(sid))


def test_lost_hook_with_no_trace_is_not_complete(capture: Capture) -> None:
    capture.hook("SessionStart")
    # A PostToolUse hook never ran at all (agent killed it). Nothing records that.
    capture.hook("Stop")
    with capture.store() as store:
        sid = store.sessions(capture.task_id)[0].session_id
        assert store.coverage(sid)[0] is Coverage.UNKNOWN
        [cp] = store.checkpoints(sid)
        assert cp.coverage is Coverage.UNKNOWN


def test_durable_marker_proves_loss(capture: Capture) -> None:
    capture.hook("SessionStart")

    def broken() -> SqliteLedgerStore:
        raise StoreFullError("disk full")

    ingest_hook(
        "PostToolUse",
        capture.payload("PostToolUse", tool_name="Read"),
        store_factory=broken,
        policy=CapturePolicy(),
        background=False,
    )
    capture.hook("Stop")
    with capture.store() as store:
        sid = store.sessions(capture.task_id)[0].session_id
        assert store.coverage(sid)[0] is Coverage.KNOWN_LOSS
        assert store.checkpoints(sid)[-1].coverage is Coverage.KNOWN_LOSS


def test_unwritable_marker_never_upgrades_coverage(capture: Capture, monkeypatch: object) -> None:
    capture.hook("SessionStart")
    marker_dir = capture.root / completeness.FAILURE_DIR
    marker_dir.write_text("not a directory")  # marker cannot be written

    def broken() -> SqliteLedgerStore:
        raise StoreFullError("disk full")

    assert not completeness.note_store_failure(capture.root, "claude_code", "cc-session-1")
    ingest_hook(
        "Stop",
        capture.payload("Stop"),
        store_factory=broken,
        policy=CapturePolicy(),
        background=False,
    )
    capture.hook("Stop")
    with capture.store() as store:
        sid = store.sessions(capture.task_id)[0].session_id
        assert store.coverage(sid)[0] is Coverage.UNKNOWN


def test_offsets_are_another_durable_signal() -> None:
    store = InMemoryLedgerStore()
    repo = store.register_repo("/r/.git", "r")
    wt = store.register_worktree(repo.repo_id, "/r", shared_mode=False)
    task, _ = store.start_task(repo.repo_id, "g")
    sid = store.open_session(
        task.task_id, "offset_adapter", "1", "x", wt.worktree_id, None, None
    ).session_id
    for offset in (1, 2):
        store.ingest(CapturedEvent(sid, EventKind.TOOL_COMPLETED, None, offset, "t", {}))
    assert store.coverage(sid)[0] is Coverage.CONTIGUOUS
    # The hook for offset 3 died before writing anything; offset 4 arrives.
    event = CapturedEvent(sid, EventKind.TOOL_COMPLETED, None, 4, "t", {})
    assert completeness.check_offset(store, event) is not None
    store.ingest(event)
    assert store.coverage(sid)[0] is Coverage.KNOWN_LOSS
