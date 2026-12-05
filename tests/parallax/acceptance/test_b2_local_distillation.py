"""B2 provider-half safety fixtures. Synthetic outcomes; no M2 benefit claim."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from parallax.contracts.policy import CapturePolicy
from parallax.distill.minimise import CLASSES, encode
from parallax.distill.store import JobStore
from parallax.distill.transport import RecordingTransport
from parallax.distill.worker import Worker
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.acceptance.conftest import Capture

WITHDRAW = """
import sys
from pathlib import Path
from parallax.store.sqlite import SqliteLedgerStore
from parallax.distill.store import JobStore
from parallax.contracts import clock
clock.set_clock(clock.FakeClock())
with SqliteLedgerStore(Path(sys.argv[1])) as ledger:
    JobStore(ledger).withdraw('fixture')
"""
CRASH_AFTER_START = """
import os, sys
from pathlib import Path
from parallax.store.sqlite import SqliteLedgerStore
from parallax.distill.store import JobStore
from parallax.distill.transport import RecordingTransport
from parallax.distill.worker import Worker
from parallax.contracts.policy import CapturePolicy
from parallax.contracts import clock
clock.set_clock(clock.FakeClock())
class Crashing(RecordingTransport):
    def begin(self, payload, authorize):
        super().begin(payload,authorize)
        os._exit(9)
with SqliteLedgerStore(Path(sys.argv[1])) as ledger:
    Worker(JobStore(ledger),Crashing('fixture',b''),lambda _session: CapturePolicy()).run_once()
"""


def prepare(capture: Capture) -> tuple[SqliteLedgerStore, JobStore, bytes]:
    capture.hook("SessionStart")
    capture.hook("Stop")
    ledger = capture.store()
    store = JobStore(ledger)
    store.grant("fixture", CLASSES)
    session = ledger.sessions(capture.task_id)[0]
    checkpoint = ledger.checkpoints(session.session_id)[0]
    assert (
        store.admit("fixture", session.session_id, checkpoint.checkpoint_id, CapturePolicy())
        == "queued"
    )
    response = encode(
        {
            "question": "What next?",
            "proposed_conclusion": "Investigate; unverified.",
            "rejected_options": [],
            "evidence_refs": [checkpoint.checkpoint_id],
        }
    )
    return ledger, store, response


def child(script: str, root: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-c", script, str(root)],
        env={**os.environ},
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )


def test_b2_withdrawal_during_initiated_request_from_another_process(capture: Capture) -> None:
    ledger, store, response = prepare(capture)
    try:

        def withdraw() -> None:
            result = child(WITHDRAW, ledger.root)
            assert result.returncode == 0, result.stderr

        transport = RecordingTransport("fixture", response, during=withdraw)
        assert (
            Worker(store, transport, lambda _session: CapturePolicy()).run_once()
            == "suppressed_after_start"
        )
        assert len(transport.started) == 1
        assert not store.drafts()
        assert store.status()["queued_bytes"] == 0
        assert store.grant("fixture", CLASSES) == 2
        assert Worker(store, transport, lambda _session: CapturePolicy()).run_once() == "idle"
    finally:
        ledger.close()


def test_b2_timeout_after_external_commit_and_restart_is_ambiguous(capture: Capture) -> None:
    ledger, store, response = prepare(capture)
    try:
        result = child(CRASH_AFTER_START, ledger.root)
        assert result.returncode == 9, result.stderr
        transport = RecordingTransport("fixture", response)
        assert (
            Worker(store, transport, lambda _session: CapturePolicy()).run_once() == "draft_staged"
        )
        assert len(transport.started) == 1
        assert store.status()["attempts"] == 2
        assert store.status()["possible_duplicate_attempts"] == 1
        with ledger.read_connection() as c:
            assert [
                r[0] for r in c.execute("SELECT outcome FROM dispatch_attempt ORDER BY outcome")
            ] == ["accepted", "ambiguous"]
    finally:
        ledger.close()
