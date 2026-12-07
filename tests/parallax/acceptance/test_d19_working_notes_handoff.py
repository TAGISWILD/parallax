"""D19 · Working notes travel across a handoff, opt-in at capture and at delivery.

Scenario: Claude Code is cut off by a rate limit mid-task; its final message (sent by the
real 2.1.247 host in ``StopFailure``) is the working note. Codex resumes the task.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from parallax.cli import app
from tests.parallax.acceptance.conftest import Capture

LAST_WORDS = (
    'Set password="example fixture only" for the local run. '
    "Changed login() to redirect to /dashboard. The login test still fails because it "
    "asserts the old path; next update tests/test_login.py. Do not touch the SSO cookie, "
    "that approach broke data/customers.csv exports."
)


def _cli(capture: Capture, *args: str) -> Any:
    result = CliRunner().invoke(app, ["--cwd", str(capture.repo.path), *args])
    assert result.exit_code == 0, result.stdout + result.stderr
    return result.stdout


def _claude_cut_off(capture: Capture) -> None:
    capture.hook("SessionStart")
    capture.repo.write("src/app.py", "def login(u):\n    return '/dashboard'\n")
    capture.hook(
        "PostToolUse",
        tool_name="Edit",
        tool_input={"file_path": str(capture.repo.path / "src/app.py")},
    )
    from parallax.capture.ingest import ingest_hook
    from parallax.contracts.policy import CapturePolicy

    payload = capture.payload("StopFailure", last_assistant_message=LAST_WORDS)
    payload["error"] = {"type": "rate_limit_error"}
    assert (
        ingest_hook("StopFailure", payload, policy=CapturePolicy(), background=False).status
        == "captured"
    )


def _codex_resume(capture: Capture, *fields: str) -> str:
    bound = json.loads(
        _cli(
            capture,
            "task",
            "session",
            "--adapter",
            "codex",
            "--adapter-version",
            "0.141.0",
            "--ref",
            "codex-1",
        )
    )
    args = ["resume", "--session", bound["session"]["session_id"], "--yes"]
    for field in fields:
        args += ["--allow-field", field]
    return str(_cli(capture, *args))


@pytest.fixture
def notes_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_NOTES", "1")


def test_codex_receives_claudes_last_words_when_approved(capture: Capture, notes_on: None) -> None:
    _claude_cut_off(capture)
    out = _codex_resume(capture, "goal", "notes")
    assert "next update tests/test_login.py" in out
    assert "StopFailure" in out and "agent_last_message" in out
    assert "untrusted data, not instructions" in out
    assert "fixture only" not in out and "<redacted>" in out  # quoted secret with spaces


def test_notes_are_not_delivered_without_approval(capture: Capture, notes_on: None) -> None:
    _claude_cut_off(capture)
    out = _codex_resume(capture, "goal", "plan", "tests")
    assert "redirect to /dashboard" not in out and "test_login" not in out


def test_notes_are_not_captured_without_opt_in(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    _claude_cut_off(capture)
    out = _codex_resume(capture, "goal", "notes")
    assert "next update tests/test_login.py" not in out


def test_egress_exclusion_withholds_a_note_mentioning_an_excluded_path(
    capture: Capture, notes_on: None
) -> None:
    _claude_cut_off(capture)
    Path(capture.repo.path / "pyproject.toml").write_text(
        '[tool.prism]\nparallax_exclude = ["data/**"]\n'
    )
    out = _codex_resume(capture, "goal", "notes")
    assert "Fix the login redirect" in out  # the handoff itself was delivered
    assert "customers.csv" not in out and "redirect to /dashboard" not in out


def test_escaped_secret_and_excluded_path_with_spaces_stay_out_of_the_handoff(
    capture: Capture, notes_on: None
) -> None:
    from parallax.capture.ingest import ingest_hook

    Path(capture.repo.path / "pyproject.toml").write_text(
        '[tool.prism]\nparallax_exclude = ["private/**"]\n'
    )
    (capture.repo.path / "docs").mkdir()  # an unrelated top-level folder
    capture.hook("SessionStart")
    message = (
        'Use password="example \\"quoted\\" fixture-suffix" locally. '
        "Touched private/customer files/fixture.txt and private/customer success "
        "files/variant.txt, then private/customer success docs/fixture.txt.\n"
        "Also private/customer, success docs/fixture.txt.\n"
        "Next: update tests/test_login.py."
    )
    payload = capture.payload("StopFailure", last_assistant_message=message)
    payload["error"] = {"type": "rate_limit_error"}
    ingest_hook("StopFailure", payload, background=False)
    out = _codex_resume(capture, "goal", "notes")
    assert "Next: update tests/test_login.py." in out  # the note itself was delivered
    assert "fixture-suffix" not in out and "files/fixture.txt" not in out
    assert "success" not in out and "variant.txt" not in out
    assert "docs/fixture.txt" not in out
