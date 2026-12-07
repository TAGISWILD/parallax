from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from parallax import cli
from parallax.contracts import CONTRACT_VERSION
from parallax.flags import FlagError, is_enabled, load_flags


def test_disabled_by_default(tmp_path: Path) -> None:
    flags = load_flags(tmp_path, environ={})
    assert not flags.enabled
    assert not (flags.capture or flags.cards or flags.distill or flags.sync)


def test_env_master_switch_and_subflag_defaults(tmp_path: Path) -> None:
    flags = load_flags(tmp_path, environ={"PARALLAX": "1"})
    assert flags.enabled and flags.capture
    assert not (flags.cards or flags.distill or flags.sync)


def test_subflags_need_master(tmp_path: Path) -> None:
    flags = load_flags(tmp_path, environ={"PARALLAX_SYNC": "1", "PARALLAX_CAPTURE": "1"})
    assert not flags.sync and not flags.capture


def test_pyproject_tool_prism_section(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.prism]\nparallax = true\nparallax_cards = true\nparallax_capture = false\n"
    )
    nested = tmp_path / "src" / "pkg"
    nested.mkdir(parents=True)
    flags = load_flags(nested, environ={})
    assert flags.enabled and flags.cards and not flags.capture


def test_env_overrides_file(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.prism]\nparallax = true\n")
    assert not load_flags(tmp_path, environ={"PARALLAX": "0"}).enabled


def test_user_config_is_lower_priority_than_project(tmp_path: Path) -> None:
    user = Path(os.environ["PRISM_CONFIG_HOME"])
    user.mkdir(parents=True)
    (user / "config.toml").write_text("[tool.prism]\nparallax = true\nparallax_sync = true\n")
    project = tmp_path / "proj"
    project.mkdir()
    assert load_flags(project, environ={}).sync
    (project / "pyproject.toml").write_text("[tool.prism]\nparallax_sync = false\n")
    flags = load_flags(project, environ={})
    assert flags.enabled and not flags.sync


def test_malformed_toml_is_ignored(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text("[tool.prism\nparallax = ")
    assert not load_flags(tmp_path, environ={}).enabled


def test_invalid_value_is_an_error_not_a_guess(tmp_path: Path) -> None:
    with pytest.raises(FlagError):
        load_flags(tmp_path, environ={"PARALLAX": "maybe"})
    assert is_enabled(tmp_path, environ={"PARALLAX": "maybe"}) is False


def test_cli_disabled(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    assert cli.main([]) == 1
    assert "Parallax is disabled" in capsys.readouterr().err


def test_cli_enabled(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PARALLAX", "1")
    assert cli.main([]) == 0
    assert "enabled" in capsys.readouterr().out


def test_cli_bad_flag(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PARALLAX", "sometimes")
    assert cli.main([]) == 2
    assert "invalid value" in capsys.readouterr().err


def test_cli_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["--version"])
    assert exc.value.code == 0
    assert f"contract v{CONTRACT_VERSION}" in capsys.readouterr().out


def test_flags_import_stays_light() -> None:
    """A disabled hook path imports parallax.flags only, never the contracts or store."""
    code = (
        "import sys, parallax.flags; "
        "loaded = [m for m in sys.modules if m.startswith('parallax.') and m != 'parallax.flags']; "
        "print(loaded)"
    )
    root = Path(__file__).resolve().parents[4]
    env = {**os.environ, "PYTHONPATH": str(root)}
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=True, env=env
    )
    assert out.stdout.strip() == "[]"
