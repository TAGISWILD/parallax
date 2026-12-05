"""Continuation impact is optional, based on saved code, and policy filtered."""

from __future__ import annotations

import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from parallax.handoff.delivery import Approval, Destination, Field
from parallax.understanding.change_impact import continuation_impact


@pytest.fixture
def fake_prism(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    calls: dict[str, Any] = {}

    class Store:
        @classmethod
        def open(cls, root: Path) -> Store:
            calls["workspace"] = root
            return cls()

        def close(self) -> None:
            calls["closed"] = True

    def impact(store: Store, budget: int, *, base_commit: str) -> dict[str, Any]:
        calls["base_commit"] = base_commit
        return {
            "base_commit": base_commit,
            "changed": [
                {
                    "symbol": "visible.change",
                    "file": "src/public.py",
                    "callers": ["caller"],
                    "tests": ["tests/test_public.py"],
                },
                {
                    "symbol": "secret.change",
                    "file": "secrets/prod.py",
                    "callers": ["secret.caller"],
                    "tests": [],
                },
            ],
            "unmapped_files": ["secrets/unknown.py"],
            "symbols_omitted": 0,
            "unmapped_omitted": 0,
        }

    for name in ("prism", "prism.navigator"):
        module = ModuleType(name)
        module.__path__ = []
        monkeypatch.setitem(sys.modules, name, module)
    module = ModuleType("prism.navigator.changed_impact")
    module.changed_impact = impact  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    module = ModuleType("prism.navigator.store")
    module.IndexStore = Store  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, module.__name__, module)
    return calls


def approved() -> Approval:
    return Approval(Destination("codex", "openai", "mcp", "test"), frozenset({Field.UNDERSTANDING}))


def test_impact_uses_saved_commit_and_hides_excluded_content(
    fake_prism: dict[str, Any], tmp_path: Path
) -> None:
    result = continuation_impact(
        tmp_path, "a" * 40, approved(), ("secrets/**",), tmp_path / "receipts.jsonl"
    )
    assert result["status"] == "available"
    assert "visible.change" in result["text"] and "tests/test_public.py" in result["text"]
    assert "secret.change" not in result["text"] and "secret.caller" not in result["text"]
    assert "secrets/unknown.py" not in result["text"]
    assert "may be stale" in result["text"] and "have not been run" in result["text"]
    assert fake_prism == {"workspace": tmp_path, "base_commit": "a" * 40, "closed": True}


def test_unapproved_impact_never_opens_index(fake_prism: dict[str, Any], tmp_path: Path) -> None:
    denied = Approval(approved().destination, frozenset())
    result = continuation_impact(tmp_path, "a" * 40, denied, (), tmp_path / "receipts")
    assert result["status"] == "withheld" and not fake_prism
    assert not (tmp_path / "receipts").exists()


def test_missing_base_is_reported_without_opening_index(
    fake_prism: dict[str, Any], tmp_path: Path
) -> None:
    assert (
        continuation_impact(tmp_path, None, approved(), (), tmp_path / "receipts")["reason"]
        == "no_saved_commit"
    )
    assert not fake_prism


def test_impact_failure_is_safe_and_closes_index(
    fake_prism: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> None:
        raise ValueError("secrets/private-key")

    monkeypatch.setattr(sys.modules["prism.navigator.changed_impact"], "changed_impact", fail)
    result = continuation_impact(tmp_path, "a" * 40, approved(), (), tmp_path / "receipts")
    assert result["status"] == "unavailable" and "secrets" not in str(result)
    assert fake_prism["closed"]
