"""P1 S08 (hook wiring), S09 (completeness) and S11 (checkpoints), end to end."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from parallax import hook
from parallax.capture import checkpoints, completeness, identity
from parallax.capture.ingest import ingest_hook
from parallax.contracts import clock, ids
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import (
    CapturedEvent,
    Coverage,
    EventKind,
    Outcome,
    RequestKind,
    TaskState,
)
from parallax.contracts.store import InMemoryLedgerStore
from parallax.store.errors import StoreFullError
from parallax.store.limits import CHECKPOINT_MIN_INTERVAL_S
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.unit.capture.conftest import SESSION, Capture

REPO_ROOT = Path(__file__).resolve().parents[4]


def bash(command: str, **response: Any) -> dict[str, Any]:
    return {"tool_name": "Bash", "tool_input": {"command": command}, "tool_response": response}


# --------------------------------------------------------------------- S08 flow


def test_full_session_is_captured(capture: Capture) -> None:
    assert capture.hook("SessionStart", source="startup").status == "captured"
    capture.hook("UserPromptSubmit", prompt="please also keep the logs")
    capture.repo.write("src/app.py", "print('fixed')\n")
    capture.hook(
        "PostToolUse",
        tool_name="Edit",
        tool_input={"file_path": str(capture.repo.path / "src/app.py")},
    )
    capture.hook(
        "PostToolUse",
        tool_name="TodoWrite",
        tool_input={"todos": [{"content": "Write test", "status": "in_progress"}]},
    )
    result = capture.hook("PostToolUse", **bash("pytest tests/test_login.py", exit_code=1))
    assert result.checkpoint_id is not None  # a test run is a trigger

    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        assert (session.adapter, session.adapter_version, session.adapter_session_ref) == (
            "claude_code",
            "2.1.247",
            SESSION,
        )
        assert session.observed_branch == "main"
        kinds = [e.kind for e in store.events(session.session_id)]
        assert kinds == [
            EventKind.SESSION_STARTED,
            EventKind.PROMPT_SUBMITTED,
            EventKind.FILE_EDITED,
            EventKind.PLAN_UPDATED,
            EventKind.COMMAND_FINISHED,
        ]
        requests = store.requests(capture.task_id)
        assert [(r.kind, r.text) for r in requests] == [
            (RequestKind.INITIAL, "Fix the login redirect"),
            (RequestKind.AMBIGUOUS, None),  # prompt text withheld by default
        ]
        [cp] = store.checkpoints(session.session_id)
        assert cp.request_seq == 2
        assert cp.plan is not None and cp.plan.items == (("in_progress", "Write test"),)
        assert cp.plan.source == "claude_code.plan"
        edit, test = cp.actions
        assert (edit.kind, edit.target, edit.outcome) == (
            EventKind.FILE_EDITED,
            "src/app.py",
            Outcome.OK,
        )
        assert test.test is not None
        assert (test.test.program, test.test.scope, test.test.outcome, test.test.exit_code) == (
            "pytest",
            "tests/test_login.py",
            Outcome.FAILED,
            1,
        )
        assert cp.observation_id is not None and test.test.observation_id == cp.observation_id
        obs = store.observation(cp.observation_id)
        assert any(e.path == "src/app.py" for e in obs.entries)
        assert cp.coverage is Coverage.UNKNOWN  # id-less adapter: never claims completeness
        assert store.task(capture.task_id).current_checkpoint_id == cp.checkpoint_id


def test_prompt_text_only_with_policy(capture: Capture) -> None:
    capture.hook(
        "UserPromptSubmit", policy=CapturePolicy(store_request_text=True), prompt="exact words"
    )
    with capture.store() as store:
        assert store.requests(capture.task_id)[-1].text == "exact words"


def test_excluded_paths_never_reach_the_store(capture: Capture) -> None:
    capture.hook(
        "PostToolUse", tool_name="Write", tool_input={"file_path": str(capture.repo.path / ".env")}
    )
    capture.hook("PostToolUse", **bash("API_KEY=sk-live-1 curl https://x.invalid", exit_code=0))
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        dumped = json.dumps([dict(e.fields) for e in store.events(session.session_id)])
    assert ".env" not in dumped and "sk-live-1" not in dumped and "x.invalid" not in dumped
    assert "tok:" in dumped


@pytest.mark.parametrize(
    ("setup", "status"),
    [
        ("unknown_adapter", "unknown_adapter"),
        ("unqualified", "unqualified"),
        ("unregistered", "unregistered"),
        ("no_task", "no_task"),
        ("task_closed", "task_closed"),
        ("no_session_ref", "no_session_ref"),
    ],
)
def test_nothing_is_captured_without_prerequisites(
    capture: Capture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, setup: str, status: str
) -> None:
    payload = capture.payload("Stop")
    if setup == "unknown_adapter":
        payload = {"cwd": payload["cwd"], "session_id": SESSION}
    elif setup == "unqualified":
        monkeypatch.setenv("PARALLAX_CLAUDE_CODE_VERSION", "1.0.0")
    elif setup == "unregistered":
        payload["cwd"] = str(tmp_path)
    elif setup == "no_task":
        with capture.store() as store:
            identity.clear_selection(capture.repo.path, store)
    elif setup == "task_closed":
        with capture.store() as store:
            store.set_task_state(capture.task_id, TaskState.COMPLETED)
    elif setup == "no_session_ref":
        del payload["session_id"]
    result = ingest_hook("Stop", payload, policy=CapturePolicy(), background=False)
    assert result.status == status
    with capture.store() as store:
        assert store.sessions(capture.task_id) == []


def test_session_is_reused_and_keeps_its_task(capture: Capture) -> None:
    first = capture.hook("SessionStart")
    second = capture.hook("Stop")
    assert first.session_id == second.session_id
    with capture.store() as store:
        repo_id = store.task(capture.task_id).repo_id
        other, _ = store.start_task(repo_id, "Other task")
        identity.select_task(capture.repo.path, store, other.task_id)
    later = capture.hook("Stop")
    assert later.session_id == first.session_id  # events stay in their originating session
    fresh = capture.hook("SessionStart", session="cc-session-2")
    with capture.store() as store:
        assert store.session(str(fresh.session_id)).task_id == other.task_id


def test_normalisation_failure_records_payload_free_gap(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.adapters.claude_code import ClaudeCodeAdapter

    capture.hook("SessionStart")

    def boom(self: Any, hook_name: str, payload: Any) -> list[CapturedEvent]:
        raise ValueError("secret payload text")

    monkeypatch.setattr(ClaudeCodeAdapter, "normalise", boom)
    capture.hook("PostToolUse", tool_name="Edit")
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        [gap] = store.gaps(session.session_id)
        assert gap.reason == "normalisation_failed"
        assert store.coverage(session.session_id)[0] is Coverage.KNOWN_LOSS


def test_store_failure_leaves_marker_then_gap(capture: Capture) -> None:
    capture.hook("SessionStart")

    def full() -> SqliteLedgerStore:
        raise StoreFullError("disk full")

    result = ingest_hook(
        "Stop",
        capture.payload("Stop"),
        store_factory=full,
        policy=CapturePolicy(),
        background=False,
    )
    assert result.status == "store_error"
    assert list((capture.root / completeness.FAILURE_DIR).glob("*.json"))
    capture.hook("Stop")
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        [gap] = store.gaps(session.session_id)
        assert "not persisted" in gap.reason
        assert store.coverage(session.session_id)[0] is Coverage.KNOWN_LOSS
    assert not list((capture.root / completeness.FAILURE_DIR).glob("*.json"))


def test_unexpected_errors_are_logged_without_payload(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    def explode(*_a: Any, **_k: Any) -> None:
        raise RuntimeError("prompt: my private plan")

    monkeypatch.setattr(identity, "resolve", explode)
    result = capture.hook("UserPromptSubmit", prompt="my private plan")
    assert result.status == "error"
    log = (capture.root / "capture.log").read_text()
    assert "RuntimeError" in log and "private" not in log


# ------------------------------------------------------------------ S11 checkpoints


def test_checkpoints_are_throttled_except_failure_and_end(
    capture: Capture, fake_clock: clock.FakeClock
) -> None:
    assert capture.hook("Stop").checkpoint_id is not None
    assert capture.hook("Stop").checkpoint_id is None  # within the interval
    assert capture.hook("StopFailure", error={"type": "rate_limit_error"}).checkpoint_id is not None
    assert capture.hook("SessionEnd").checkpoint_id is not None
    fake_clock.advance(timedelta(seconds=CHECKPOINT_MIN_INTERVAL_S + 1))
    assert capture.hook("Stop").checkpoint_id is not None
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        assert [c.seq for c in store.checkpoints(session.session_id)] == [1, 2, 3, 4]


def test_actions_cover_only_events_since_previous_checkpoint(
    capture: Capture, fake_clock: clock.FakeClock
) -> None:
    capture.hook("PostToolUse", **bash("pytest", exit_code=0))
    fake_clock.advance(timedelta(minutes=5))
    capture.hook("PostToolUse", **bash("pytest", interrupted=True))
    fake_clock.advance(timedelta(minutes=5))
    capture.hook("PostToolUse", **bash("pytest"))
    capture.hook("StopFailure")
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        cps = store.checkpoints(session.session_id)
        outcomes = [[a.outcome for a in c.actions] for c in cps]
    assert outcomes == [
        [Outcome.OK],
        [Outcome.INTERRUPTED],
        [Outcome.UNKNOWN],
        [Outcome.FAILED],  # the TURN_FAILED itself
    ]
    assert checkpoints.covered_until(cps[-1]) == 4


def test_over_budget_observation_is_queued_and_attached_later(capture: Capture) -> None:
    result = ingest_hook(
        "Stop", capture.payload("Stop"), policy=CapturePolicy(), background=False, scan_budget_ms=0
    )
    assert result.checkpoint_id is not None and result.observation_queued
    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        [first] = store.checkpoints(session.session_id)
        assert first.observation_id is None
        assert checkpoints.queued(store.root) == [session.session_id]
        from parallax.capture.policy import load_token_key

        [attached] = checkpoints.run_observation_queue(
            store, store.root, CapturePolicy(), load_token_key(store.root)
        )
        assert attached.seq == 2 and attached.observation_id is not None
        assert attached.source_last == first.source_last and attached.actions == ()
        assert store.checkpoints(session.session_id)[0] == first  # immutable
        assert checkpoints.queued(store.root) == []


def test_observation_queue_is_bounded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(checkpoints, "OBSERVE_QUEUE_MAX", 2)
    assert checkpoints.queue_observation(tmp_path, "a")
    assert checkpoints.queue_observation(tmp_path, "a")  # deduplicated
    assert checkpoints.queue_observation(tmp_path, "b")
    assert not checkpoints.queue_observation(tmp_path, "c")
    assert checkpoints.queued(tmp_path) == ["a", "b"]


def test_should_checkpoint_rules() -> None:
    def ev(kind: EventKind, **fields: Any) -> CapturedEvent:
        return CapturedEvent("s", kind, None, None, "2026-01-01T00:00:00.000Z", fields)

    now = "2026-01-01T00:00:10.000Z"
    recent = "2026-01-01T00:00:00.000Z"
    assert checkpoints.should_checkpoint(ev(EventKind.TURN_STOPPED), None, now=now)
    assert not checkpoints.should_checkpoint(ev(EventKind.TURN_STOPPED), recent, now=now)
    assert checkpoints.should_checkpoint(ev(EventKind.SESSION_ENDED), recent, now=now)
    assert not checkpoints.should_checkpoint(
        ev(EventKind.COMMAND_FINISHED, program="ls"), None, now=now
    )
    assert checkpoints.should_checkpoint(
        ev(EventKind.COMMAND_FINISHED, test_scope="."), None, now=now
    )
    assert not checkpoints.should_checkpoint(ev(EventKind.FILE_EDITED), None, now=now)


# ------------------------------------------------------------------ S09 completeness


def _offset_store() -> tuple[InMemoryLedgerStore, str]:
    store = InMemoryLedgerStore()
    repo = store.register_repo("/r/.git", "r")
    wt = store.register_worktree(repo.repo_id, "/r", shared_mode=False)
    task, _ = store.start_task(repo.repo_id, "g")
    session = store.open_session(task.task_id, "transcript", "1", "x", wt.worktree_id, None, None)
    return store, session.session_id


def test_offset_jump_records_known_loss() -> None:
    store, sid = _offset_store()
    for offset in (1, 2, 3):
        event = CapturedEvent(sid, EventKind.TOOL_COMPLETED, None, offset, "t", {})
        assert completeness.check_offset(store, event) is None
        store.ingest(event)
    assert store.coverage(sid)[0] is Coverage.CONTIGUOUS
    late = CapturedEvent(sid, EventKind.TOOL_COMPLETED, None, 7, "t", {})
    gap = completeness.check_offset(store, late)
    assert gap is not None and (gap.from_ref, gap.to_ref) == ("4", "6")
    store.ingest(late)
    assert store.coverage(sid)[0] is Coverage.KNOWN_LOSS
    assert (
        store.ingest(CapturedEvent(sid, EventKind.TOOL_COMPLETED, None, 2, "t", {})) == "duplicate"
    )


def test_capture_status_reports_staleness_and_limits(
    capture: Capture, fake_clock: clock.FakeClock
) -> None:
    capture.hook("SessionStart")
    from parallax.adapters.claude_code import MANIFEST_V2

    with capture.store() as store:
        [session] = store.sessions(capture.task_id)
        fresh = completeness.capture_status(store, session.session_id, MANIFEST_V2)
        assert fresh.stalled is False and fresh.coverage is Coverage.UNKNOWN
        assert fresh.known_omissions == MANIFEST_V2.known_omissions
        later = clock.format_time(fake_clock.peek() + timedelta(hours=1))
        assert (
            completeness.capture_status(store, session.session_id, None, now=later).stalled is True
        )
        assert completeness.capture_status(store, session.session_id, None).known_omissions == (
            "adapter version not qualified",
        )


def test_admission_reasons_are_categories_only() -> None:
    store, sid = _offset_store()
    completeness.record_admission_failure(store, sid, "contains the secret prompt")
    assert store.gaps(sid)[0].reason == "normalisation_failed"


# ------------------------------------------------------------------ hook entry


def test_run_hook_is_bounded_with_a_slow_store(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")

    def slow() -> SqliteLedgerStore:
        time.sleep(3)
        return capture.store()

    start = time.monotonic()
    finished = hook.run_hook(
        "Stop", capture.payload("Stop"), budget_ms=200, store_factory=slow, background=False
    )
    elapsed = time.monotonic() - start
    assert finished is False and elapsed < 1.0


def test_run_hook_disabled_does_nothing(capture: Capture) -> None:
    assert hook.run_hook("Stop", capture.payload("Stop")) is True
    with capture.store() as store:
        assert store.sessions(capture.task_id) == []


def test_run_hook_survives_garbage(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    assert hook.parse_payload("{not json") == {}
    assert hook.parse_payload("[1, 2]") == {}
    assert hook.run_hook("Stop", {"cwd": 12}, budget_ms=2000) in (True, False)


def test_enabled_run_hook_captures(capture: Capture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    assert hook.run_hook(
        "SessionStart", capture.payload("SessionStart"), budget_ms=10_000, background=False
    )
    with capture.store() as store:
        assert len(store.sessions(capture.task_id)) == 1


def _run_module(
    stdin: str, env_extra: dict[str, str], *args: str
) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "PYTHONPATH": str(REPO_ROOT), **env_extra}
    code = (
        "import sys, runpy\n"
        "sys.argv = ['parallax.hook', *sys.argv[1:]]\n"
        "try:\n    runpy.run_module('parallax.hook', run_name='__main__')\n"
        "except SystemExit as e:\n    code = e.code\nelse:\n    code = 0\n"
        "loaded = sorted(m for m in sys.modules if m.startswith('parallax'))\n"
        "print(code, ' '.join(loaded))\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code, *args],
        input=stdin,
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )


def test_disabled_hook_process_imports_no_capture_code(tmp_path: Path) -> None:
    payload = json.dumps({"cwd": str(tmp_path), "session_id": "s", "permission_mode": "default"})
    out = _run_module(payload, {"PARALLAX": "0"}, "Stop")
    code, loaded = out.stdout.strip().split(" ", 1)
    assert code == "0"
    assert set(loaded.split()) <= {
        "parallax",
        "parallax.flags",
        "parallax.hook",
        "parallax.store",
        "parallax.store.limits",
    }


def test_hook_process_always_exits_zero(tmp_path: Path) -> None:
    out = _run_module(
        "garbage",
        {"PARALLAX": "1", "PARALLAX_HOME": str(tmp_path / "h")},
        "Stop",
        "--adapter",
        "claude_code",
    )
    assert out.stdout.split(" ", 1)[0] == "0", out.stderr


def test_ids_used_in_tests_are_valid() -> None:
    assert ids.is_id(ids.new_id())
