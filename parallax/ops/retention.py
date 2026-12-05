"""Conservative retention: every checkpoint/handoff and its session is retained.

Only old events on closed tasks with no checkpoints are optional. Pins are local
advisory metadata; safety does not depend on retaining a separate pin file because
all checkpointed sessions are protected even without it.
"""

from __future__ import annotations

import json
import os
from datetime import timedelta
from typing import Any

from parallax.contracts import clock, ids
from parallax.store.lock import FileLock
from parallax.store.sqlite import SqliteLedgerStore


def pin(store: SqliteLedgerStore, task_id: str, checkpoint_id: str) -> None:
    if not any(
        c.checkpoint_id == checkpoint_id
        for s in store.sessions(task_id)
        for c in store.checkpoints(s.session_id)
    ):
        raise ValueError("checkpoint does not belong to the task")
    path = store.root.resolve() / "pinned-handoffs.json"
    with FileLock(store.root / "ops.lock", 5000):
        values = json.loads(path.read_text()) if path.exists() else []
        if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
            raise ValueError("invalid pin registry; no retention was performed")
        values = sorted(set(values) | {checkpoint_id})
        temporary = path.with_name(f".pins-{ids.new_id()}.tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            with os.fdopen(fd, "w") as stream:
                json.dump(values, stream)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def prune(store: SqliteLedgerStore, days: int = 30, apply: bool = False) -> dict[str, Any]:
    if days < 1 or isinstance(days, bool):
        raise ValueError("retention days must be positive")
    cutoff = clock.format_time(clock.parse_time(clock.now()) - timedelta(days=days))
    with store.write_transaction() as conn:
        rows = conn.execute(
            """SELECT e.session_id, e.local_seq FROM captured_event e
            JOIN session s ON s.session_id=e.session_id JOIN task t ON t.task_id=s.task_id
            WHERE t.state IN ('completed','abandoned') AND e.observed_at < ?
            AND NOT EXISTS (SELECT 1 FROM checkpoint c WHERE c.session_id=e.session_id)
            ORDER BY e.observed_at, e.session_id, e.local_seq LIMIT 10001""",
            (cutoff,),
        ).fetchall()
        batch_limited = len(rows) > 10000
        rows = rows[:10000]
        if apply:
            for session_id in sorted({str(row[0]) for row in rows}):
                conn.execute(
                    "INSERT INTO capture_gap VALUES (?, ?, NULL, NULL, ?, ?)",
                    (ids.new_id(), session_id, "retention_removed_optional_events", clock.now()),
                )
                conn.execute(
                    "UPDATE session_capture_state SET coverage=CASE WHEN coverage='unknown' THEN 'unknown' ELSE 'known_loss' END WHERE session_id=?",
                    (session_id,),
                )
            conn.executemany("DELETE FROM captured_event WHERE session_id=? AND local_seq=?", rows)
    return {
        "schema_version": 1,
        "candidate_events": len(rows),
        "batch_limited": batch_limited,
        "deleted_events": len(rows) if apply else 0,
        "checkpoints_deleted": 0,
        "handoffs_deleted": 0,
        "cutoff": cutoff,
        "dry_run": not apply,
    }
