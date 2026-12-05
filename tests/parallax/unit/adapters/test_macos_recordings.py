"""Exact-version macOS recordings; no inherited capability claims."""

from pathlib import Path

import pytest

from parallax.adapters.registry import get
from parallax.contracts.records import EventKind, Outcome
from tests.parallax.fixtures import replay

ROOT = Path(__file__).resolve().parents[2] / "fixtures/adapters"


@pytest.mark.parametrize(
    ("adapter", "version", "scenario"),
    [
        ("codex", "0.161.0", "normal"),
        ("claude_code", "2.1.317", "normal-and-auth-failure"),
    ],
)
def test_macos_recorded_capabilities(adapter: str, version: str, scenario: str) -> None:
    manifest = get(adapter).manifest(version)
    assert manifest is not None
    runtime = ROOT.parents[3] / "parallax/adapters" / f"{adapter}-{version}.toml"
    assert runtime.read_bytes() == (ROOT / adapter / version / "manifest.toml").read_bytes()
    events = replay(adapter, version, scenario)
    assert {e.kind for e in events} == {
        kind for kind, value in manifest.events.items() if value == "yes"
    }
    assert manifest.can_be_contiguous is False
    assert all(value == "unknown" for value in manifest.delivery.values())
    commands = [e for e in events if e.kind is EventKind.COMMAND_FINISHED]
    assert commands[0].fields["outcome"] == Outcome.UNKNOWN.value
    if adapter == "claude_code":
        assert commands[-1].fields["outcome"] == Outcome.FAILED.value
        failure = next(e for e in events if e.kind is EventKind.TURN_FAILED)
        assert failure.fields["rate_limited"] is False
    assert get(adapter).manifest(version + "-unobserved") is None
