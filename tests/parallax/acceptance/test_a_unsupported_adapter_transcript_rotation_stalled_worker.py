"""v5 §11 · A · Unsupported adapter, transcript rotation, stalled worker (capture side).

Required observation: the declared fallback works; unavailable observations remain
unknown; local handoff needs no server. (Tests run with the network blocked.)
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from parallax.capture import checkpoints, completeness
from parallax.capture.ingest import ingest_hook
from parallax.contracts import clock
from parallax.contracts.policy import CapturePolicy
from tests.parallax.acceptance.conftest import Capture


def test_unsupported_adapter_falls_back_without_capture(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    unknown_shape = {"cwd": str(capture.repo.path), "conversationId": "x", "workspacePaths": []}
    assert ingest_hook("Stop", unknown_shape, policy=CapturePolicy()).status == "unknown_adapter"
    monkeypatch.setenv("PARALLAX_CLAUDE_CODE_VERSION", "9.9.9")
    assert capture.hook("Stop").status == "unqualified"
    monkeypatch.delenv("PARALLAX_CLAUDE_CODE_VERSION")
    assert capture.hook("Stop").status == "unqualified"  # unknown version is not qualified
    with capture.store() as store:
        assert store.sessions(capture.task_id) == []


def test_transcript_rotation_keeps_session_identity(capture: Capture) -> None:
    capture.hook("SessionStart", transcript_path="/home/dev/.claude/projects/a/one.jsonl")
    capture.hook("Stop", transcript_path="/home/dev/.claude/projects/a/two.jsonl")
    resumed = capture.hook("SessionStart", session="cc-session-2", source="resume")
    with capture.store() as store:
        sessions = store.sessions(capture.task_id)
        assert len(sessions) == 2
        first, second = sessions
        assert len(store.events(first.session_id)) == 2  # events stay in their session
        assert resumed.session_id == second.session_id


def test_stalled_background_worker_leaves_observation_unknown(
    capture: Capture, fake_clock: clock.FakeClock
) -> None:
    from parallax.adapters.claude_code import MANIFEST_V2

    result = ingest_hook(
        "Stop", capture.payload("Stop"), policy=CapturePolicy(), background=False, scan_budget_ms=0
    )
    assert result.observation_queued
    fake_clock.advance(timedelta(hours=2))  # the worker never ran
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        [cp] = store.checkpoints(session.session_id)
        assert cp.observation_id is None
        assert checkpoints.queued(store.root) == [session.session_id]
        status = completeness.capture_status(store, session.session_id, MANIFEST_V2)
        assert status.stalled is True
        assert status.last_checkpoint_at == cp.committed_at
