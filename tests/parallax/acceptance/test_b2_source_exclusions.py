from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, BinaryIO

import pytest
from typer.testing import CliRunner

from parallax.capture import identity
from parallax.capture.checkpoints import build_draft
from parallax.capture.policy import PathPolicy, apply_policy, encode_scope, minimise_command
from parallax.cli import app
from parallax.contracts import clock
from parallax.contracts.policy import CapturePolicy
from parallax.contracts.records import CapturedEvent, Checkpoint, EventKind
from parallax.distill.minimise import CLASSES, encode, minimise
from parallax.distill.minimise import response as validate_response
from parallax.distill.policy import source_policy
from parallax.distill.store import JobStore
from parallax.distill.transport import RecordingTransport
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.acceptance.conftest import Capture

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib


def checkpoint(
    capture: Capture,
    ledger: SqliteLedgerStore,
    kind: EventKind,
    target: str,
    policy: CapturePolicy,
    program: str = "pytest",
) -> Checkpoint:
    reg = identity.resolve(capture.repo.path, ledger)
    assert reg is not None
    session = ledger.open_session(
        capture.task_id, "fixture", "1", None, reg.worktree.worktree_id, None, None
    )
    paths = PathPolicy(capture.repo.path, policy, True, b"synthetic-token-key")
    fields = (
        {"target_path": target, "outcome": "ok"}
        if kind == EventKind.FILE_EDITED
        else {"program": program, "test_scope": target, "outcome": "failed", "exit_code": 1}
    )
    ledger.ingest(
        CapturedEvent(
            session.session_id, kind, None, None, clock.now(), apply_policy(fields, paths)
        )
    )
    return ledger.commit_checkpoint(build_draft(ledger, session, None))


@pytest.mark.parametrize("kind", [EventKind.FILE_EDITED, EventKind.COMMAND_FINISHED])
@pytest.mark.parametrize("outside", [False, True])
def test_opaque_capture_dependencies_withhold_entire_action(
    capture: Capture, kind: EventKind, outside: bool
) -> None:
    target = str(capture.repo.path.parent / "outside.py") if outside else "private/hidden.py"
    if kind == EventKind.COMMAND_FINISHED:
        target = "tests/visible.py\n" + target
    policy = CapturePolicy(exclude_globs=("private/**",))
    with capture.store() as ledger:
        cp = checkpoint(capture, ledger, kind, target, policy)
        assert "tok:" in (cp.actions[0].target or "") or (
            cp.actions[0].test is not None and "tok:" in (cp.actions[0].test.scope or "")
        )
        # Even a later policy without the original glob cannot authorize opaque provenance.
        payload = json.loads(minimise(cp, CLASSES, CapturePolicy()))
        assert payload["action_categories"] == payload["results"] == {}
        assert payload["outcome_summaries"] == []


def test_narrow_capture_allowlist_withholds_edits_without_a_target(capture: Capture) -> None:
    policy = CapturePolicy(
        allowed_fields=CapturePolicy().allowed_fields - {"target_path"},
        exclude_globs=("private/**",),
    )
    with capture.store() as ledger:
        cp = checkpoint(capture, ledger, EventKind.FILE_EDITED, "private/hidden.py", policy)
        assert cp.actions[0].target is None
        payload = json.loads(minimise(cp, CLASSES, CapturePolicy()))
        assert payload["action_categories"] == payload["results"] == {}
        assert payload["outcome_summaries"] == []


@pytest.mark.parametrize(
    "when", ["admission", "queued", "initiation", "response", "staging", "unchanged"]
)
def test_cli_uses_source_policy_when_invoked_from_another_worktree(
    capture: Capture, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_DISTILL", "1")
    other = tmp_path / "worker-checkout"
    capture.repo.git("worktree", "add", "-b", "worker-checkout", str(other))
    source_config = capture.repo.path / "pyproject.toml"
    source_config.write_text("[tool.prism]\nparallax_exclude = []\n")
    (other / "pyproject.toml").write_text("[tool.prism]\nparallax_exclude = []\n")

    def exclude() -> None:
        source_config.write_text('[tool.prism]\nparallax_exclude = ["src/private.py"]\n')

    with capture.store() as ledger:
        cp = checkpoint(capture, ledger, EventKind.FILE_EDITED, "src/private.py", CapturePolicy())
        store = JobStore(ledger)
        store.grant("fixture", CLASSES)
        if when == "admission":
            exclude()
        runner = CliRunner()
        args = ["--cwd", str(other), "distill"]
        result = runner.invoke(
            app,
            [
                *args,
                "enqueue",
                "--provider",
                "fixture",
                "--session",
                cp.session_id,
                "--checkpoint",
                cp.checkpoint_id,
            ],
        )
        assert result.exit_code == 0, result.output
        assert json.loads(result.stdout)["result"] == "queued"
        with ledger.read_connection() as conn:
            payload = json.loads(conn.execute("SELECT payload FROM hosted_job").fetchone()[0])
        assert payload["action_categories"] == ({} if when == "admission" else {"file_edited": 1})
        if when == "queued":
            exclude()
        response = encode(
            {
                "question": "What next?",
                "proposed_conclusion": "Investigate.",
                "rejected_options": [],
                "evidence_refs": [cp.checkpoint_id],
            }
        )
        transport = RecordingTransport(
            "fixture",
            response,
            before=exclude if when == "initiation" else None,
            during=exclude if when == "response" else None,
        )

        def factory(endpoint: str, model: str, *, local_only_server: bool) -> RecordingTransport:
            return transport

        if when == "staging":
            calls = 0

            def change_after_validation(raw: bytes, refs: set[str], policy: CapturePolicy) -> bytes:
                nonlocal calls
                clean = validate_response(raw, refs, policy)
                calls += 1
                if calls == 1:
                    exclude()
                return clean

            monkeypatch.setattr("parallax.distill.worker.response", change_after_validation)
        monkeypatch.setattr("parallax.distill.transport.LoopbackTransport", factory)
        result = runner.invoke(
            app,
            [
                *args,
                "run",
                "--endpoint",
                "http://127.0.0.1:1/api/generate",
                "--model",
                "fixture",
                "--local-only-server",
            ],
        )
        assert result.exit_code == 0, result.output
        expected = {
            "queued": "rejected_before_start",
            "initiation": "failed_before_start",
            "response": "suppressed_after_start",
            "staging": "suppressed_after_start",
        }.get(when, "draft_staged")
        assert json.loads(result.stdout)["result"] == expected
        assert bool(store.drafts()) == (when in {"admission", "unchanged"})
        assert len(transport.started) == (0 if when in {"queued", "initiation"} else 1)


@pytest.mark.parametrize("failure", ["missing", "replaced", "malformed", "disabled"])
def test_source_policy_fails_closed(
    capture: Capture, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.delenv("PARALLAX_DISTILL", raising=False)
    (capture.repo.path / "pyproject.toml").write_text("[tool.prism]\nparallax_distill = true\n")
    with capture.store() as ledger:
        cp = checkpoint(capture, ledger, EventKind.FILE_EDITED, "src/visible.py", CapturePolicy())
        assert isinstance(source_policy(ledger, cp.session_id), CapturePolicy)
        if failure == "missing":
            ledger.refresh_worktree(ledger.session(cp.session_id).worktree_id, "/missing-worktree")
        elif failure == "replaced":
            reg = identity.resolve(capture.repo.path, ledger)
            assert reg is not None
            (reg.dirs.git_dir / identity.WORKTREE_ID_FILE).write_text("{}")
        else:
            (capture.repo.path / "pyproject.toml").write_text(
                "[broken" if failure == "malformed" else "[tool.prism]\nparallax_distill = false\n"
            )
        with pytest.raises(ValueError):
            source_policy(ledger, cp.session_id)


@pytest.mark.parametrize("which", ["project", "user"])
@pytest.mark.parametrize("environment_enabled", [False, True])
def test_source_policy_uses_the_validated_snapshot_if_file_changes(
    capture: Capture, monkeypatch: pytest.MonkeyPatch, which: str, environment_enabled: bool
) -> None:
    from parallax.flags import prism_config_home

    for variable in ("PARALLAX", "PARALLAX_DISTILL"):
        if environment_enabled:
            monkeypatch.setenv(variable, "1")
        else:
            monkeypatch.delenv(variable, raising=False)
    config = (
        (capture.repo.path / "pyproject.toml")
        if which == "project"
        else prism_config_home() / "config.toml"
    )
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(
        '[tool.prism]\nparallax = true\nparallax_distill = true\nparallax_exclude = ["src/private.py"]\n'
    )
    real_load = tomllib.load
    reads = 0

    def mutate_after_parse(stream: BinaryIO, *args: Any, **kwargs: Any) -> dict[str, Any]:
        nonlocal reads
        parsed = real_load(stream, *args, **kwargs)
        if Path(str(stream.name)) == config:
            reads += 1
            config.write_text("[malformed")
        return parsed

    with capture.store() as ledger:
        cp = checkpoint(capture, ledger, EventKind.FILE_EDITED, "src/private.py", CapturePolicy())
        monkeypatch.setattr(tomllib, "load", mutate_after_parse)
        policy = source_policy(ledger, cp.session_id)
        payload = json.loads(minimise(cp, CLASSES, policy))
        assert payload["action_categories"] == payload["results"] == {}
        assert payload["outcome_summaries"] == []
        assert reads == 1
        # A new boundary must validate the now-malformed file, not reuse an old cache.
        with pytest.raises(ValueError):
            source_policy(ledger, cp.session_id)


@pytest.mark.parametrize(
    "command",
    [
        "pytest private/test_hidden.py",
        "python -m pytest private/test_hidden.py",
        "echo ready && pytest private/test_hidden.py",
    ],
)
def test_narrow_capture_allowlist_withholds_commands_without_verified_scope(
    capture: Capture, command: str
) -> None:
    summary = minimise_command(command)
    assert summary.test_scope == ("private/test_hidden.py",)
    policy = CapturePolicy(
        allowed_fields=CapturePolicy().allowed_fields - {"test_scope"},
        exclude_globs=("private/**",),
    )
    with capture.store() as ledger:
        cp = checkpoint(
            capture,
            ledger,
            EventKind.COMMAND_FINISHED,
            encode_scope(summary.test_scope),
            policy,
            summary.program,
        )
        assert cp.actions[0].test is None
        payload = json.loads(minimise(cp, CLASSES, policy))
        assert payload["action_categories"] == payload["results"] == {}
        assert payload["outcome_summaries"] == []
        visible = checkpoint(
            capture,
            ledger,
            EventKind.COMMAND_FINISHED,
            "tests/visible.py",
            CapturePolicy(),
            summary.program,
        )
        assert json.loads(minimise(visible, CLASSES, policy))["action_categories"] == {
            "command_finished": 1
        }
