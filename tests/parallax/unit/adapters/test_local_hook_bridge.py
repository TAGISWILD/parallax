"""Exercise the real bridge flag resolver and reject untrusted version aliases."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[4]


@pytest.fixture
def bridge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "local_hook_bridge", ROOT / "scripts/parallax_local_hook.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    for key in ("PARALLAX", "PARALLAX_CAPTURE", "PARALLAX_CODEX_VERSION"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("PRISM_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("PARALLAX_HOST_BINARY", "/invented/codex")
    monkeypatch.setattr(sys, "argv", ["bridge", "codex", "SessionStart"])
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "codex-cli 0.161.0\n"),
    )
    return module


def run_bridge(
    bridge: ModuleType, monkeypatch: pytest.MonkeyPatch, payload: dict[str, Any]
) -> list[str]:
    captured: list[str] = []
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(
        "parallax.capture.ingest.ingest_hook",
        lambda hook_name, *_args, **_kwargs: captured.append(hook_name),
    )
    assert bridge.main() == 0
    return captured


@pytest.mark.parametrize("scope", ["project", "user"])
@pytest.mark.parametrize("flag", ["parallax", "parallax_capture"])
def test_file_opt_out_is_not_overridden(
    bridge: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    scope: str,
    flag: str,
) -> None:
    config = tmp_path / ("pyproject.toml" if scope == "project" else "config/config.toml")
    config.parent.mkdir(parents=True, exist_ok=True)
    settings = {"parallax": True, "parallax_capture": True, flag: False}
    config.write_text(
        "[tool.prism]\n" + "".join(f"{k} = {str(v).lower()}\n" for k, v in settings.items())
    )
    assert run_bridge(bridge, monkeypatch, {"cwd": str(tmp_path)}) == []


def test_no_opt_in_does_not_capture(
    bridge: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert run_bridge(bridge, monkeypatch, {"cwd": str(tmp_path)}) == []


@pytest.mark.parametrize("flag", ["PARALLAX", "PARALLAX_CAPTURE"])
def test_environment_opt_out_is_preserved(
    bridge: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_CAPTURE", "1")
    monkeypatch.setenv(flag, "0")
    assert run_bridge(bridge, monkeypatch, {"cwd": str(tmp_path)}) == []


@pytest.mark.parametrize("scope", ["project", "user", "environment"])
def test_explicit_opt_in_captures_and_disables_optional_features(
    bridge: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    if scope == "environment":
        monkeypatch.setenv("PARALLAX", "1")
    else:
        config = tmp_path / ("pyproject.toml" if scope == "project" else "config/config.toml")
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text("[tool.prism]\nparallax = true\nparallax_capture = true\n")
    for name in ("CARDS", "DISTILL", "SYNC"):
        monkeypatch.setenv(f"PARALLAX_{name}", "1")
    assert run_bridge(bridge, monkeypatch, {"cwd": str(tmp_path)}) == ["SessionStart"]
    from parallax.flags import load_flags

    flags = load_flags(tmp_path)
    assert not flags.cards and not flags.distill and not flags.sync


@pytest.mark.parametrize("key", ["version", "codex_version", "cli_version"])
@pytest.mark.parametrize("declared", ["0.141.0", "0.999.0", "invalid", None, 161])
def test_every_conflicting_version_is_refused(
    bridge: ModuleType,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    key: str,
    declared: object,
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    payload = {"cwd": str(tmp_path), "version": "0.161.0", key: declared}
    assert run_bridge(bridge, monkeypatch, payload) == []


def test_matching_payload_version_captures(
    bridge: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    assert run_bridge(
        bridge, monkeypatch, {"cwd": str(tmp_path), "version": "codex-cli 0.161.0"}
    ) == ["SessionStart"]


@pytest.mark.parametrize("key", ["version", "claude_code_version"])
def test_claude_conflicting_version_is_refused(
    bridge: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, key: str
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setattr(sys, "argv", ["bridge", "claude_code", "SessionStart"])
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "2.1.317 (Claude Code)"),
    )
    assert run_bridge(bridge, monkeypatch, {"cwd": str(tmp_path), key: "2.1.47"}) == []


def test_unrecorded_binary_version_does_not_capture(
    bridge: ModuleType, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, "codex-cli 0.999.0"),
    )
    assert run_bridge(bridge, monkeypatch, {"cwd": str(tmp_path), "version": "0.161.0"}) == []
