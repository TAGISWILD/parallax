from __future__ import annotations

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from tests.benchmarks.parallax.sanitize import sanitize
from tests.parallax.fixtures import replay

RECORDER = Path(__file__).resolve().parents[2] / "benchmarks/parallax/recorder.py"


def record(path: Path, payload: dict[str, Any]) -> None:
    result = subprocess.run(
        [sys.executable, str(RECORDER)],
        input=json.dumps(payload),
        text=True,
        capture_output=True,
        env={**os.environ, "PARALLAX_RECORD_FILE": str(path)},
        timeout=15,
        check=True,
    )
    assert result.stdout == result.stderr == ""


@pytest.mark.parametrize("adapter", ["codex", "claude_code"])
def test_record_sanitize_replay(tmp_path: Path, adapter: str) -> None:
    raw = tmp_path / "private.jsonl"
    dest = tmp_path / adapter / "1.2.3" / "switch.jsonl"
    dest.parent.mkdir(parents=True)
    cases: list[tuple[str, dict[str, Any]]] = [
        ("UserPromptSubmit", {"prompt": "hidden request"}),
        (
            "PostToolUse",
            {
                "tool_name": "Bash",
                "tool_input": {"command": "pytest /home/alice/test_hidden.py"},
                "tool_response": {"exit_code": 1, "stderr": "sk-secret"},
                "https://private.example": ["sensitive text"],
            },
        ),
    ]
    for hook, fields in cases:
        record(raw, {"hook_event_name": hook, "session_id": "private-session", **fields})
    sanitize(raw, dest)
    content = dest.read_text()
    assert all(word not in content for word in ("hidden", "private", "alice", "sk-", "sensitive"))
    sanitize(raw, dest)
    assert dest.read_text() == content
    events = replay(adapter, "1.2.3", "switch", root=tmp_path)
    assert events == replay(adapter, "1.2.3", "switch", root=tmp_path)
    assert [e.kind.value for e in events] == ["prompt_submitted", "command_finished"]
    assert events[0].fields["adapter_session_ref"] == events[1].fields["adapter_session_ref"]
    assert events[0].observed_at < events[1].observed_at
    assert events[1].fields["outcome"] == "failed"
    assert events[1].fields["program"] == "pytest"


def test_bad_recording_preserves_destination(tmp_path: Path) -> None:
    raw, dest = tmp_path / "raw", tmp_path / "published"
    record(raw, {"hook_event_name": "Stop"})
    with raw.open("a") as stream:
        stream.write("incomplete")
    dest.write_text("previous")
    with pytest.raises(ValueError, match="row 2"):
        sanitize(raw, dest)
    assert dest.read_text() == "previous"
    with pytest.raises(ValueError, match="distinct"):
        sanitize(raw, raw)


def test_hook_survives_unwritable_destination(tmp_path: Path) -> None:
    record(tmp_path / "absent" / "raw", {"hook_event_name": "Stop"})


def test_malformed_stdin_kept_for_private_diagnosis(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    subprocess.run(
        [sys.executable, str(RECORDER), "Stop"],
        input=b"{partial",
        env={**os.environ, "PARALLAX_RECORD_FILE": str(raw)},
        check=True,
    )
    row = json.loads(raw.read_text())
    assert (row["hook"], row["stdin"], row["exit_code"]) == ("Stop", "{partial", None)
    with pytest.raises(ValueError, match="row 1"):
        sanitize(raw, tmp_path / "fixture")


def test_concurrent_hooks(tmp_path: Path) -> None:
    path = tmp_path / "raw"
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda i: record(path, {"hook_event_name": "Stop", "offset": i}), range(8)))
    offsets = [
        json.loads(json.loads(line)["stdin"])["offset"] for line in path.read_text().splitlines()
    ]
    assert sorted(offsets) == list(range(8))


def test_replay_requires_fixture_names() -> None:
    with pytest.raises(ValueError, match="fixture name"):
        replay("codex", "..", "scenario")


def test_patch_paths_remain_linked_without_file_contents(tmp_path: Path) -> None:
    raw = tmp_path / "private"
    dest = tmp_path / "codex/1.2.3/edit.jsonl"
    dest.parent.mkdir(parents=True)
    target = "C:\\Users\\private-user\\secret.py"
    patch = f"*** Begin Patch\n*** Update File: {target}\n@@\n+private contents\n*** End Patch"
    for name, tool_input in [("apply_patch", {"input": patch}), ("Edit", {"file_path": target})]:
        record(raw, {"hook_event_name": "PostToolUse", "tool_name": name, "tool_input": tool_input})
    sanitize(raw, dest)
    assert "private" not in dest.read_text()
    first, second = replay("codex", "1.2.3", "edit", root=tmp_path)
    assert first.fields["target_path"] == second.fields["target_path"]


def test_secret_scan_rejects_unsafe_output(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.benchmarks.parallax.sanitize import Sanitizer

    raw, dest = tmp_path / "raw", tmp_path / "published"
    record(raw, {"hook_event_name": "Stop", "prompt": "sk-test-canary"})
    # Exercise the final scan independently of the field policy.
    monkeypatch.setattr(Sanitizer, "text", lambda self, key, value: value)
    with pytest.raises(ValueError, match="row 1"):
        sanitize(raw, dest)
    assert not dest.exists()
