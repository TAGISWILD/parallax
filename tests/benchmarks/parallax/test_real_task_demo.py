"""The deterministic half of the real-task demonstration, with no model or network.

It drives the real MCP server through a stdio client and a throwaway repository, so the
negative, ownership, stale-checkpoint and privacy cases are reproduced on every full test run.
The live Codex to Claude Code run is not part of the test suite: it needs signed-in apps and
spends model tokens (see ``real_task_demo.py`` and ``docs/evidence/m1-real-task-demo.md``).
"""

from __future__ import annotations

import json
import subprocess
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from tests.benchmarks.parallax import demo_support, real_task_demo
from tests.benchmarks.parallax.demo_support import FIXTURE_FILES, Sandbox, _app_env
from tests.benchmarks.parallax.real_task_demo import live_failures, protocol_cases


def test_protocol_cases(tmp_path: Path) -> None:
    checks = protocol_cases(tmp_path, sys.executable)
    failed = [f"{c.name}: {c.observed}" for c in checks if not c.ok]
    assert not failed
    assert {c.name.split()[0] for c in checks} >= {
        "N1",
        "N2",
        "N3",
        "N4",
        "O1",
        "O2",
        "S1",
        "S2",
        "P1",
    }


def test_sandbox_never_points_at_a_real_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX_HOME", str(tmp_path / "real-home"))
    monkeypatch.setenv("PARALLAX_WORKSPACE", str(tmp_path / "real-repo"))
    sb = Sandbox(tmp_path / "sandbox")
    env = sb.env()
    assert env["PARALLAX_HOME"] == str(sb.store)
    assert env["PARALLAX_WORKSPACE"] == str(sb.repo)
    assert str(tmp_path / "real-home") not in env.values()


def test_fixture_secrets_are_fake_and_excluded_by_default() -> None:
    from parallax.handoff.delivery import is_excluded

    for name in (".env", "secrets/notes.txt"):
        assert name in FIXTURE_FILES
        assert is_excluded(name)
    assert "not-a-real-key" in FIXTURE_FILES[".env"]
    assert not is_excluded("valid_cursor")


def test_sandbox_consent_is_accepted_by_the_production_loader(tmp_path: Path) -> None:
    from parallax.installer import load_capture_consent, load_consent

    sb = Sandbox(tmp_path / "sandbox")
    sb.write_consent(["codex", "claude_code"])
    assert load_consent(sb.store) == {"codex", "claude_code"}
    assert load_capture_consent(sb.store) == {"codex", "claude_code"}


@pytest.mark.parametrize("app", ["codex", "claude"])
def test_app_launch_disables_hooks_without_changing_signin_home(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, app: str
) -> None:
    calls: list[tuple[list[str], dict[str, str]]] = []

    def fake_run(command: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((command, kwargs["env"]))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(demo_support, "_which", lambda name: name)
    monkeypatch.setattr(demo_support, "app_version", lambda name: "fixture-version")
    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("HOME", str(tmp_path / "signin-home"))
    monkeypatch.setenv("USERPROFILE", str(tmp_path / "signin-home"))
    sb = Sandbox(tmp_path / "sandbox")
    if app == "codex":
        demo_support.run_codex(sb, "synthetic prompt", tmp_path / "out", "fixture")
    else:
        demo_support.run_claude(sb, "synthetic prompt", tmp_path / "out", "fixture")
    command, env = calls[0]
    assert env["PARALLAX"] == "0"
    assert env["PARALLAX_HOME"] == str(sb.store)
    assert env["HOME"] == env["USERPROFILE"] == str(tmp_path / "signin-home")
    if app == "codex":
        assert "features.hooks=false" in command
    else:
        assert json.loads(command[command.index("--settings") + 1])["disableAllHooks"] is True


@pytest.mark.parametrize("wrapper_enables_capture", [False, True])
def test_configured_host_hook_cannot_write_to_the_original_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, wrapper_enables_capture: bool
) -> None:
    original_config = tmp_path / "original-config"
    original_config.mkdir()
    (original_config / "config.toml").write_text("[tool.prism]\nparallax = true\n")
    original_store = tmp_path / "original-store"
    original_store.mkdir()
    sentinel = original_store / "preserved"
    sentinel.write_bytes(b"original history")
    monkeypatch.setenv("PRISM_CONFIG_HOME", str(original_config))
    monkeypatch.setenv("PARALLAX_HOME", str(original_store))
    monkeypatch.setenv("PARALLAX", "1")
    sb = Sandbox(tmp_path / "sandbox")
    sb.repo.mkdir(parents=True)
    env = _app_env(sb)
    assert env["PARALLAX"] == "0"
    if wrapper_enables_capture:
        env["PARALLAX"] = "1"
    hook = """
from pathlib import Path
from parallax.flags import load_flags
from parallax.store.paths import store_root
if load_flags(Path.cwd()).capture:
    root = store_root()
    root.mkdir(parents=True, exist_ok=True)
    (root / 'hook-write').write_text('synthetic capture')
"""
    subprocess.run([sys.executable, "-I", "-c", hook], cwd=sb.repo, env=env, check=True, timeout=10)
    assert list(original_store.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"original history"
    assert (sb.store / "hook-write").exists() == wrapper_enables_capture
    assert sb.server_env()["HOME"] == str(sb.root / "mcp-home")
    assert sb.server_env()["USERPROFILE"] == str(sb.root / "mcp-home")


def _successful_live_record() -> dict[str, Any]:
    return {
        **{key: {"exit_code": 0, "timed_out": False} for key in ("agent_a", "agent_b", "agent_c")},
        "task_id": "synthetic-task",
        "wall_total_s": 1,
        "test_before": {"exit_code": 1},
        "test_after_b": {"exit_code": 0},
        "a_final_save": {"saved": True, "is_error": False, "understanding_id": "a"},
        "b_final_save": {"saved": True, "is_error": False, "understanding_id": "b"},
        "b_accept": {"took_over": True, "handoff_id": "handoff", "is_error": False},
        "c_read": {"understanding_id": "b", "is_error": False, "content_available": True},
    }


@pytest.mark.parametrize(
    ("key", "replacement"),
    [
        ("agent_a", {"exit_code": 1}),
        ("agent_b", {"exit_code": 0, "timed_out": True}),
        ("agent_c", {"exit_code": 1}),
        ("test_after_b", {"exit_code": 1}),
        ("a_final_save", None),
        ("b_final_save", {"saved": False, "is_error": True}),
        ("b_accept", {"took_over": False}),
        ("c_read", {"understanding_id": "a", "is_error": False, "content_available": True}),
        ("c_read", {"understanding_id": "b", "is_error": False, "content_available": False}),
    ],
)
def test_failed_live_milestones_return_nonzero_without_launching_apps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str, replacement: Any
) -> None:
    record = deepcopy(_successful_live_record())
    record[key] = replacement
    assert live_failures(record)
    monkeypatch.setattr(real_task_demo, "live_demo", lambda *args, **kwargs: record)
    assert (
        real_task_demo.main(["live", "--out", str(tmp_path / "out"), "--root", str(tmp_path)]) == 1
    )


def test_successful_live_milestones_return_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record = _successful_live_record()
    assert not live_failures(record)
    monkeypatch.setattr(real_task_demo, "live_demo", lambda *args, **kwargs: record)
    assert (
        real_task_demo.main(["live", "--out", str(tmp_path / "out"), "--root", str(tmp_path)]) == 0
    )
