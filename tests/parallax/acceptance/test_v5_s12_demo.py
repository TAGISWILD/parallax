"""v5 §12 fixture-driven two-adapter demo; live M1 remains a separate gate."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from parallax.capture import identity
from parallax.capture.ingest import ingest_hook
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import Area, Comparison, FsStability
from parallax.handoff.packet import PacketBuilder
from parallax.handoff.render import render
from parallax.handoff.resume import ResumeService
from parallax.handoff.worktrees import create
from parallax.observe.worktree import observe_worktree
from tests.parallax.acceptance.conftest import Capture
from tests.parallax.gitrepo import GitRepo


def test_v5_s12_shared_then_isolated_workflow(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Use P1's actual normalizers, capture pipeline and observer, with synthetic payloads."""
    monkeypatch.setenv("PARALLAX_CODEX_VERSION", "0.141.0")
    capture.repo.write("src/app.py", 'print("task A")\n')
    capture.repo.git("add", "src/app.py")
    capture.repo.write("scratch.py", "scratch = True\n")
    capture.hook("SessionStart")
    result = capture.hook(
        "PostToolUse",
        tool_name="Bash",
        tool_input={"command": "pytest tests/test_login.py"},
        tool_response={"exit_code": 1},
    )
    assert result.status == "captured"
    with capture.store() as store:
        source = store.sessions(capture.task_id)[0]
        checkpoint = store.checkpoints(source.session_id)[-1]
        assert checkpoint.observation_id is not None
        saved = store.observation(checkpoint.observation_id)
        assert {(e.path, e.area) for e in saved.entries} >= {
            ("src/app.py", Area.STAGED),
            ("scratch.py", Area.UNTRACKED),
        }
        assert checkpoint.actions[-1].test is not None
        assert checkpoint.actions[-1].test.outcome.value == "failed"
        reg = identity.resolve(capture.repo.path, store)
        assert reg is not None
        store.refresh_worktree(reg.worktree.worktree_id, str(capture.repo.path), True)
        unrelated, _ = store.start_task(reg.repo.repo_id, "Unrelated task B")
        identity.select_task(capture.repo.path, store, unrelated.task_id)
    # Adapter 2 edits and restages the same bytes. The ledger does not invent
    # authorship for changes made in a shared checkout.
    capture.repo.write("src/app.py", 'print("task B intervened")\n')
    capture.repo.git("add", "src/app.py")
    payload: dict[str, Any] = {
        "cwd": str(capture.repo.path),
        "session_id": "codex-other",
        "codex_version": "0.141.0",
    }
    for hook, extra in [
        ("PostToolUse", {"tool_name": "Edit", "tool_input": {"file_path": "src/app.py"}}),
        ("Stop", {}),
    ]:
        result = ingest_hook(
            hook, {**payload, **extra}, adapter_name="codex", background=False, scan_budget_ms=10000
        )
        assert result.status == "captured", result
    with capture.store() as store:
        selection = ResumeService(store).select(capture.task_id)
        assert selection.selected_checkpoint.checkpoint_id == checkpoint.checkpoint_id
        reg = identity.resolve(capture.repo.path, store)
        assert reg is not None
        fresh = observe_worktree(reg.worktree, CapturePolicy(), 10000, token_key=b"x" * 32)
        packet = PacketBuilder(store).build(selection, fresh)
        changed = [r for r in packet.comparison.paths if r.path == "src/app.py"]
        assert changed and changed[0].result is Comparison.UNKNOWN
        assert packet.comparison.index_fingerprint is Comparison.CHANGED
        # P1 staged git: IDs are not qualified SHA-256 content digests.
        assert all(r.attribution == "unknown" for r in changed)
        assert packet.actions[-1].action.test == checkpoint.actions[-1].test
        text = render(packet, 32768).text
        assert "failed" in text.lower() and checkpoint.checkpoint_id in text
        assert store.sessions(unrelated.task_id)[0].adapter == "codex"
        successor = store.open_session(
            capture.task_id,
            "codex",
            "0.141.0",
            "successor",
            reg.worktree.worktree_id,
            reg.branch,
            reg.head,
        )
        assert ResumeService(store).take_over(selection, successor.session_id).result.ok
        # Separate worktrees have their own index and files, but still require
        # separate external resources such as databases and ports.
        separate = create(store, reg, "isolated", "HEAD")
        isolated = GitRepo(Path(separate.worktree.last_seen_path))
        original_index = capture.repo.git("write-tree")
        isolated.write("src/app.py", 'print("isolated")\n')
        isolated.git("add", "src/app.py")
        assert capture.repo.git("write-tree") == original_index
        assert (
            capture.repo.path.joinpath("src/app.py").read_text() == 'print("task B intervened")\n'
        )
        assert isolated.git("write-tree") != original_index


@pytest.mark.parametrize("variant", ["scan_limit", "capture_failure"])
def test_v5_s12_omission_variants_stay_unknown(
    capture: Capture, variant: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    capture.repo.write("large.py", "x" * 100)
    if variant == "scan_limit":
        assert capture.hook("Stop", policy=CapturePolicy(max_entry_bytes=1)).status == "captured"
    else:
        capture.hook("SessionStart")

        def fail(*args: Any, **kwargs: Any) -> Any:
            raise OSError("fixture capture failure")

        with monkeypatch.context() as m:
            m.setattr("parallax.capture.ingest.apply_policy", fail)
            assert capture.hook("Stop").status == "captured"
        capture.hook("Stop")
    with capture.store() as store:
        selection = ResumeService(store).select(capture.task_id)
        reg = identity.resolve(capture.repo.path, store)
        assert reg is not None
        # A missing destination and a partial one must never appear as a clean match.
        destination = observe_worktree(
            reg.worktree, CapturePolicy(max_entry_bytes=1), 10000, token_key=b"x" * 32
        )
        packet = PacketBuilder(store).build(
            selection, replace(destination, stability=FsStability.PARTIAL)
        )
        assert packet.comparison.has_unknowns
        assert packet.comparison.working_fingerprint is Comparison.UNKNOWN
        if variant == "capture_failure":
            assert packet.gaps and packet.coverage.value != "contiguous"
