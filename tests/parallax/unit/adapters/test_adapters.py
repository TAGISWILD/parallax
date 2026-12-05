"""P1 S06/S07: Claude Code and Codex adapters.

Two layers: every fixture under ``tests/parallax/fixtures/adapters`` is replayed
through ``normalise`` (regression lock; P3 replaces the provisional fixtures with
recorded ones), and hand-written tests pin the semantics independently.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from parallax.adapters import registry
from parallax.adapters.base import UNKNOWN_VERSION, parse_version, record_version
from parallax.adapters.claude_code import ClaudeCodeAdapter
from parallax.adapters.codex import CodexAdapter
from parallax.contracts.adapters import Adapter
from parallax.contracts.policy import DEFAULT_ALLOWED_FIELDS
from parallax.contracts.records import EventKind

FIXTURES = Path(__file__).resolve().parents[2] / "fixtures" / "adapters"
FIXTURE_FILES = sorted(FIXTURES.rglob("*.json"))


def test_fixtures_exist_for_both_adapters() -> None:
    adapters = {f.relative_to(FIXTURES).parts[0] for f in FIXTURE_FILES}
    assert adapters == {"claude_code", "codex"}


@pytest.mark.parametrize("fixture", FIXTURE_FILES, ids=lambda p: f"{p.parent.parent.name}/{p.stem}")
def test_fixture_replay(fixture: Path) -> None:
    doc = json.loads(fixture.read_text(encoding="utf-8"))
    adapter = registry.get(fixture.relative_to(FIXTURES).parts[0])
    events = adapter.normalise(doc["hook"], doc["payload"])
    got = [{"kind": e.kind.value, "fields": dict(e.fields)} for e in events]
    assert got == doc["expected"]
    for event in events:
        assert set(event.fields) <= DEFAULT_ALLOWED_FIELDS
        assert event.source_event_id is None and event.source_offset is None  # event_ids "none"
        assert event.session_id == ""
        assert event.observed_at.endswith("Z")


@pytest.mark.parametrize("fixture", FIXTURE_FILES, ids=lambda p: f"{p.parent.parent.name}/{p.stem}")
def test_fixtures_are_sanitised(fixture: Path) -> None:
    text = fixture.read_text(encoding="utf-8")
    doc = json.loads(text)
    assert doc["provisional"] is True
    for forbidden in ("C:\\Users", "/Users/", "sk-", "ghp_", "BEGIN PRIVATE KEY"):
        assert forbidden not in text


def _cc(hook: str, **payload: Any) -> list[tuple[EventKind, dict[str, Any]]]:
    events = ClaudeCodeAdapter().normalise(
        hook, {"session_id": "s1", "permission_mode": "default", **payload}
    )
    return [(e.kind, dict(e.fields)) for e in events]


def _cx(hook: str, **payload: Any) -> list[tuple[EventKind, dict[str, Any]]]:
    events = CodexAdapter().normalise(hook, {"session_id": "s2", "turn_id": "t", **payload})
    return [(e.kind, dict(e.fields)) for e in events]


# ---------------------------------------------------------------- Claude Code


def test_claude_lifecycle_events() -> None:
    assert _cc("SessionStart")[0][0] is EventKind.SESSION_STARTED
    assert _cc("Stop")[0][0] is EventKind.TURN_STOPPED
    assert _cc("PreCompact")[0][0] is EventKind.COMPACTING
    assert _cc("SessionEnd")[0][0] is EventKind.SESSION_ENDED
    assert _cc("SessionStart")[0][1]["adapter_session_ref"] == "s1"


def test_claude_prompt_text_is_never_an_event_field() -> None:
    [(kind, fields)] = _cc("UserPromptSubmit", prompt="my secret plan")
    assert kind is EventKind.PROMPT_SUBMITTED
    assert "my secret plan" not in json.dumps(fields)
    assert ClaudeCodeAdapter().request_text("UserPromptSubmit", {"prompt": "x"}) == "x"
    assert ClaudeCodeAdapter().request_text("Stop", {"prompt": "x"}) is None


def test_claude_rate_limit_only_from_structured_signal() -> None:
    assert _cc("StopFailure", error={"type": "rate_limit_error"})[0][1]["rate_limited"] is True
    assert _cc("StopFailure", error_type="rate_limit")[0][1]["rate_limited"] is True
    text_only = _cc("StopFailure", error="You hit the rate limit")
    assert text_only[0] == (
        EventKind.TURN_FAILED,
        {"adapter_session_ref": "s1", "rate_limited": False},
    )


def test_claude_commands_never_keep_raw_text() -> None:
    [(kind, fields)] = _cc(
        "PostToolUse",
        tool_name="Bash",
        tool_input={"command": "curl -H 'Authorization: Bearer secret123' https://x.invalid"},
        tool_response={"exit_code": 0},
    )
    assert kind is EventKind.COMMAND_FINISHED
    assert "secret123" not in json.dumps(fields)
    assert fields["program"] == "curl" and fields["outcome"] == "ok" and "test_scope" not in fields


def test_claude_test_outcomes_stay_distinct() -> None:
    def outcome(hook: str, response: Any) -> str:
        return str(
            _cc(hook, tool_name="Bash", tool_input={"command": "pytest"}, tool_response=response)[
                0
            ][1]["outcome"]
        )

    assert outcome("PostToolUse", {"exit_code": 1}) == "failed"
    assert outcome("PostToolUse", {"exit_code": 0}) == "ok"
    assert outcome("PostToolUse", {"interrupted": True}) == "interrupted"
    assert outcome("PostToolUse", {}) == "unknown"
    assert outcome("PostToolUseFailure", None) == "failed"


def test_claude_plan_capture() -> None:
    [(kind, fields)] = _cc(
        "PostToolUse",
        tool_name="TodoWrite",
        tool_input={"todos": [{"content": "a", "status": "pending"}, {"bogus": True}]},
    )
    assert kind is EventKind.PLAN_UPDATED
    assert json.loads(str(fields["plan_items"])) == [["pending", "a"]]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"tool_name": 5},
        {"tool_name": "Edit", "tool_input": "not a dict"},
        {"tool_name": "Bash", "tool_input": {"command": ["not", "a", "string"]}},
        {"tool_name": "TodoWrite", "tool_input": {"todos": "nope"}},
    ],
)
def test_claude_malformed_payloads_do_not_crash(payload: dict[str, Any]) -> None:
    ClaudeCodeAdapter().normalise("PostToolUse", payload)


def test_unknown_hooks_produce_nothing() -> None:
    assert _cc("Notification") == [] and _cx("Notification") == []


def test_claude_delivery_rendering() -> None:
    rendered = ClaudeCodeAdapter().render_delivery("SessionStart", "context")
    assert rendered is not None
    assert json.loads(rendered)["hookSpecificOutput"]["additionalContext"] == "context"
    assert ClaudeCodeAdapter().render_delivery("PostToolUse", "x") is None


# ---------------------------------------------------------------------- Codex


def test_codex_patch_lists_every_file_once() -> None:
    patch = (
        "*** Begin Patch\n*** Update File: a.py\n*** Update File: a.py\n"
        "*** Delete File: old.py\n*** Update File: b.py\n*** Move to: c.py\n*** End Patch"
    )
    events = _cx("PostToolUse", tool_name="apply_patch", tool_input={"input": patch})
    assert [f["target_path"] for _, f in events] == ["a.py", "old.py", "b.py", "c.py"]


def test_codex_wrapped_shell_test() -> None:
    [(kind, fields)] = _cx(
        "PostToolUse",
        tool_name="shell",
        tool_input={"command": ["bash", "-lc", "pytest tests/test_a.py"]},
        tool_response={"exit_code": 1},
    )
    assert kind is EventKind.COMMAND_FINISHED
    assert (fields["program"], fields["test_scope"], fields["outcome"]) == (
        "pytest",
        "tests/test_a.py",
        "failed",
    )


def test_codex_has_no_invented_failure_events() -> None:
    assert _cx("StopFailure") == [] and _cx("SessionEnd") == []
    assert CodexAdapter().manifest("0.141.0") is not None
    assert CodexAdapter().manifest("0.141.0").supports(EventKind.TURN_FAILED) == "unknown"  # type: ignore[union-attr]


def test_codex_delivery_is_plain_text() -> None:
    assert CodexAdapter().render_delivery("SessionStart", "ctx") == "ctx"
    assert CodexAdapter().render_delivery("Stop", "ctx") is None


# ------------------------------------------------------------ qualification


@pytest.mark.parametrize(
    ("adapter", "version", "qualified"),
    [
        (ClaudeCodeAdapter(), "2.1.247", True),
        (ClaudeCodeAdapter(), "2.1.248", False),
        (ClaudeCodeAdapter(), "2", False),
        (ClaudeCodeAdapter(), "20.1.0", False),
        (ClaudeCodeAdapter(), "1.0.0", False),
        (ClaudeCodeAdapter(), UNKNOWN_VERSION, False),
        (CodexAdapter(), "0.141.0", True),
        (CodexAdapter(), "0.141.1", False),
        (CodexAdapter(), "0.1620.0", False),
        (CodexAdapter(), "0.163.0", False),
    ],
)
def test_only_pinned_versions_qualify(adapter: Adapter, version: str, qualified: bool) -> None:
    assert (adapter.manifest(version) is not None) is qualified


def test_manifests_never_claim_contiguous_capture() -> None:
    for name in registry.ADAPTERS:
        for manifest in registry.ADAPTERS[name].manifests.values():
            assert manifest.can_be_contiguous is False
            assert manifest.fixtures


def test_version_detection_order(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    adapter = ClaudeCodeAdapter(tmp_path)
    assert adapter.detect_version({}) == UNKNOWN_VERSION
    record_version(tmp_path, "claude_code", "2.0.1")
    assert adapter.detect_version({}) == "2.0.1"
    monkeypatch.setenv("PARALLAX_CLAUDE_CODE_VERSION", "claude 2.0.9 (Claude Code)")
    assert adapter.detect_version({}) == "2.0.9"
    assert adapter.detect_version({"version": "2.1.0"}) == "2.1.0"


def test_parse_version() -> None:
    assert parse_version("2.0.14 (Claude Code)") == "2.0.14"
    assert parse_version("codex-cli 0.162.0") == "0.162.0"
    assert parse_version("no version here") is None


def test_adapters_satisfy_protocol() -> None:
    for cls in registry.ADAPTERS.values():
        assert isinstance(cls(), Adapter)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"transcript_path": "C:\\Users\\x\\.claude\\projects\\a.jsonl"}, "claude_code"),
        ({"transcript_path": "/home/x/.codex/sessions/r.jsonl"}, "codex"),
        ({"permission_mode": "default"}, "claude_code"),
        ({"turn_id": "t"}, "codex"),
        ({"host": "claude-code"}, "claude_code"),
        ({"conversationId": "x"}, None),
        ({}, None),
    ],
)
def test_detect_adapter(payload: dict[str, Any], expected: str | None) -> None:
    assert registry.detect(payload) == expected


def test_unknown_adapter_name() -> None:
    with pytest.raises(KeyError):
        registry.get("antigravity")
