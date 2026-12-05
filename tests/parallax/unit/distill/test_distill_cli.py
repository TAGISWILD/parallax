from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from parallax.cli import app


def test_distill_commands_inert_with_master_off(tmp_path: Path, parallax_home: Path) -> None:
    result = CliRunner().invoke(app, ["--cwd", str(tmp_path), "distill", "status"])
    assert result.exit_code == 1
    assert not parallax_home.exists()


def test_consent_and_worker_flag_are_independent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    args = ["--cwd", str(tmp_path), "distill"]
    runner = CliRunner()
    result = runner.invoke(app, [*args, "consent", "grant", "--provider", "fixture"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["generation"] == 1
    result = runner.invoke(
        app,
        [*args, "run", "--endpoint", "http://127.0.0.1:11434/api/generate", "--model", "fixture"],
    )
    assert result.exit_code == 2
    assert "off by default" in result.output
    result = runner.invoke(app, [*args, "consent", "withdraw", "--provider", "fixture"])
    assert result.exit_code == 0, result.output
    result = runner.invoke(app, [*args, "consent", "status", "--provider", "fixture"])
    assert json.loads(result.stdout)["consent"]["active"] is False
