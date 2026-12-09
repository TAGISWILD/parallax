"""The deterministic half of the real-task demonstration, with no model or network.

It drives the real MCP server through a stdio client and a throwaway repository, so the
negative, ownership, stale-checkpoint and privacy cases are reproduced on every full test run.
The live Codex to Claude Code run is not part of the test suite: it needs signed-in apps and
spends model tokens (see ``real_task_demo.py`` and ``docs/evidence/m1-real-task-demo.md``).
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from tests.benchmarks.parallax.demo_support import FIXTURE_FILES, Sandbox
from tests.benchmarks.parallax.real_task_demo import protocol_cases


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
