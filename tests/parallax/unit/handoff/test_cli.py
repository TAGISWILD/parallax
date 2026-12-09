from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from parallax.adapters import registry
from parallax.capture import identity
from parallax.cli import app
from parallax.contracts import clock
from parallax.contracts.records import Checkpoint, Coverage
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.gitrepo import GitRepo

runner = CliRunner()


@dataclass
class World:
    repo: GitRepo
    task_id: str
    source_id: str
    successor_id: str
    checkpoint: Checkpoint

    def invoke(self, *args: str, input: str | None = None) -> Any:
        return runner.invoke(app, ["--cwd", str(self.repo.path), *args], input=input)


@pytest.fixture
def world(git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch) -> World:
    monkeypatch.setenv("PARALLAX", "1")
    with SqliteLedgerStore() as store:
        reg = identity.register(git_repo.path, store)
        task, _ = store.start_task(reg.repo.repo_id, "private goal")
        identity.select_task(git_repo.path, store, task.task_id)
        source = store.open_session(
            task.task_id, "fixture", "1", "source", reg.worktree.worktree_id, reg.branch, reg.head
        )
        checkpoint = store.commit_checkpoint(
            Checkpoint(
                "",
                source.session_id,
                0,
                None,
                None,
                1,
                None,
                (),
                Coverage.UNKNOWN,
                None,
                clock.now(),
            )
        )
        successor = store.open_session(
            task.task_id,
            "fixture",
            "1",
            "successor",
            reg.worktree.worktree_id,
            reg.branch,
            reg.head,
        )
    return World(git_repo, task.task_id, source.session_id, successor.session_id, checkpoint)


def test_commands_are_inert_when_disabled(git_repo: GitRepo, parallax_home: Path) -> None:
    result = runner.invoke(app, ["--cwd", str(git_repo.path), "task", "start", "goal"])
    assert result.exit_code == 1
    assert not parallax_home.exists()


def test_register_start_select_list_status_and_requests(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    args = ["--cwd", str(git_repo.path)]
    assert runner.invoke(app, [*args, "repo", "register"]).exit_code == 0
    created = runner.invoke(app, [*args, "task", "start", "goal"])
    assert created.exit_code == 0, created.output
    task_id = json.loads(created.stdout)["task_id"]
    for command in (
        ["task", "select", task_id],
        ["task", "amend", "new detail"],
        ["task", "amend", "unclear", "--ambiguous"],
        ["task", "replace", "replacement"],
        ["task", "retry"],
    ):
        result = runner.invoke(app, [*args, *command])
        assert result.exit_code == 0, result.output
    status = json.loads(runner.invoke(app, [*args, "status"]).stdout)
    assert status["schema_version"] == 1 and status["task"]["task_id"] == task_id
    assert status["attempt"]["seq"] == 2
    with SqliteLedgerStore() as store:
        assert [r.kind.value for r in store.requests(task_id)] == [
            "initial",
            "amendment",
            "ambiguous",
            "replacement",
        ]
        assert len(store.attempts(task_id)) == 2
    listing = json.loads(runner.invoke(app, [*args, "task", "list"]).stdout)
    assert listing["tasks"][0]["task_id"] == task_id


def test_session_binding_does_not_take_over_holder(world: World) -> None:
    result = world.invoke(
        "task", "session", "--adapter", "fixture", "--adapter-version", "1", "--ref", "other"
    )
    assert result.exit_code == 0, result.output
    with SqliteLedgerStore() as store:
        assert store.task(world.task_id).holder_session_id == world.source_id


def test_handoff_json_is_versioned_and_read_only(world: World) -> None:
    result = world.invoke("handoff", "show", "--json")
    assert result.exit_code == 0, result.output
    packet = json.loads(result.stdout)
    assert packet["schema_version"] == 1
    assert packet["packet"]["task"]["initial_goal"] == "private goal"
    with SqliteLedgerStore() as store:
        assert store.task(world.task_id).holder_generation == 0
        assert len(store.checkpoints(world.source_id)) == 1


def _source_packet(repo: GitRepo, adapter: str, version: str) -> dict[str, Any]:
    with SqliteLedgerStore() as store:
        reg = identity.register(repo.path, store)
        task, _ = store.start_task(reg.repo.repo_id, "goal")
        identity.select_task(repo.path, store, task.task_id)
        source = store.open_session(
            task.task_id, adapter, version, "source", reg.worktree.worktree_id, reg.branch, reg.head
        )
        store.commit_checkpoint(
            Checkpoint(
                "",
                source.session_id,
                0,
                None,
                None,
                1,
                None,
                (),
                Coverage.UNKNOWN,
                None,
                clock.now(),
            )
        )
    result = runner.invoke(app, ["--cwd", str(repo.path), "handoff", "show", "--json"])
    assert result.exit_code == 0, result.output
    packet: dict[str, Any] = json.loads(result.stdout)["packet"]
    return packet


def test_handoff_uses_pinned_source_manifest(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    manifest = registry.get("claude_code").manifest("2.1.247")
    assert manifest is not None
    packet = _source_packet(git_repo, "claude_code", "2.1.247")
    assert "unqualified_adapter" not in packet["labels"]
    for omission in manifest.known_omissions:
        assert omission in packet["capability_limits"]


def test_handoff_labels_unpinned_source_version_unqualified(
    git_repo: GitRepo, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    assert registry.get("claude_code").manifest("0.0.1") is None
    packet = _source_packet(git_repo, "claude_code", "0.0.1")
    assert "unqualified_adapter" in packet["labels"]
    assert "unknown_completeness" in packet["labels"]


def test_resume_denial_does_not_change_holder(world: World) -> None:
    result = world.invoke("resume", "--session", world.successor_id, input="n\n")
    assert result.exit_code == 1, result.output
    assert "private goal" not in result.output
    with SqliteLedgerStore() as store:
        assert store.task(world.task_id).holder_session_id == world.source_id
        assert not store.handoffs(world.task_id)


def test_resume_yes_uses_policy_then_takes_over_once(world: World, parallax_home: Path) -> None:
    result = world.invoke(
        "resume", "--session", world.successor_id, "--yes", "--allow-field", "goal"
    )
    assert result.exit_code == 0, result.output
    assert "private goal" in result.stdout
    with SqliteLedgerStore() as store:
        assert store.task(world.task_id).holder_session_id == world.successor_id
        assert store.task(world.task_id).holder_generation == 1
        assert len(store.handoffs(world.task_id)) == 1
    assert (parallax_home / "delivery" / "receipts.jsonl").exists()


def test_resume_does_not_retry_after_checkpoint_during_confirmation(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def confirm(*args: object, **kwargs: object) -> bool:
        with SqliteLedgerStore() as store:
            store.commit_checkpoint(replace(world.checkpoint, checkpoint_id=""))
        return True

    monkeypatch.setattr("parallax.cli.typer.confirm", confirm)
    result = world.invoke("resume", "--session", world.successor_id)
    assert result.exit_code == 4, result.output
    assert "No automatic retry" in result.output
    with SqliteLedgerStore() as store:
        assert not store.handoffs(world.task_id)
        assert store.task(world.task_id).holder_session_id == world.source_id


def test_resume_log_failure_exposes_no_preview_or_takeover(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: object, **kwargs: object) -> None:
        raise OSError("receipt unavailable")

    monkeypatch.setattr("parallax.handoff.delivery_log.LocalDeliveryLog.record", fail)
    result = world.invoke(
        "resume", "--session", world.successor_id, "--yes", "--allow-field", "goal"
    )
    assert result.exit_code == 2
    assert "private goal" not in result.output
    with SqliteLedgerStore() as store:
        assert not store.handoffs(world.task_id)


def test_repository_config_cannot_grant_delivery_fields(world: World) -> None:
    world.repo.write("pyproject.toml", '[tool.prism]\nparallax_delivery_fields = ["goal"]\n')
    result = world.invoke("resume", "--session", world.successor_id, "--yes")
    assert result.exit_code == 0, result.output
    assert "private goal" not in result.stdout


def test_private_user_approval_is_destination_scoped(world: World, parallax_home: Path) -> None:
    path = parallax_home / "delivery.toml"
    path.write_text(
        '[[approvals]]\nadapter="fixture"\nadapter_version="1"\nprovider="provider-a"\npoint="cli"\nfields=["goal"]\n'
    )
    path.chmod(0o600)
    denied = world.invoke(
        "resume", "--session", world.successor_id, "--provider", "provider-b", input="n\n"
    )
    assert "private goal" not in denied.stdout
    allowed = world.invoke(
        "resume", "--session", world.successor_id, "--provider", "provider-a", input="n\n"
    )
    assert "private goal" in allowed.stderr
    assert not allowed.stdout


def test_worktree_new_is_isolated_registered_and_rejects_traversal(world: World) -> None:
    bad = world.invoke("worktree", "new", "../outside")
    assert bad.exit_code == 2
    result = world.invoke("worktree", "new", "parallel", "--from", "HEAD")
    assert result.exit_code == 0, result.output
    record = json.loads(result.stdout)["worktree"]
    assert record["shared_mode"] is False
    path = Path(record["last_seen_path"])
    assert path != world.repo.path
    with SqliteLedgerStore() as store:
        reg = identity.resolve(path, store)
        assert reg is not None
        assert reg.worktree.worktree_id == record["worktree_id"]
        assert reg.repo.repo_id == store.task(world.task_id).repo_id
        assert identity.selected_task(reg.dirs, store) is None


def test_shared_warning_is_once_per_session(world: World) -> None:
    with SqliteLedgerStore() as store:
        reg = identity.resolve(world.repo.path, store)
        assert reg is not None
        store.refresh_worktree(reg.worktree.worktree_id, str(world.repo.path), True)
    first = world.invoke("resume", "--session", world.successor_id, input="n\n")
    second = world.invoke("resume", "--session", world.successor_id, input="n\n")
    assert "Holder generations do not fence" in first.output
    assert "Holder generations do not fence" not in second.output
    assert "private goal" not in first.output


def test_start_warns_about_other_holder_without_claiming_liveness(world: World) -> None:
    result = world.invoke("task", "start", "unrelated task")
    assert result.exit_code == 0, result.output
    assert "liveness is unverified" in result.output
    assert "worktree new" in result.output


def test_old_attempt_session_cannot_be_used_for_resume(world: World) -> None:
    assert world.invoke("task", "retry").exit_code == 0
    result = world.invoke("resume", "--session", world.successor_id, "--yes")
    assert result.exit_code == 2
    with SqliteLedgerStore() as store:
        assert not store.handoffs(world.task_id)


def test_ops_commands_roundtrip_without_taking_ownership(world: World, tmp_path: Path) -> None:
    archive = tmp_path / "task.pxl"
    exported = world.invoke("task", "export", world.task_id)
    assert exported.exit_code == 0, exported.output
    archive.write_text(exported.stdout)
    result = world.invoke("task", "import", str(archive))
    assert result.exit_code == 0, result.output
    imported = json.loads(result.stdout)
    assert imported["selected"] is False and imported["files_restored"] is False
    assert imported["task_id"] != world.task_id
    assert world.invoke("handoff", "pin").exit_code == 0
    assert world.invoke("retention").exit_code == 0
    dest = tmp_path / "backup.db"
    assert world.invoke("backup", str(dest)).exit_code == 0
    assert dest.exists()
    report = world.invoke("doctor", "--share")
    assert report.exit_code == 0, report.output
    assert "private goal" not in report.stdout and str(world.repo.path) not in report.stdout
    with SqliteLedgerStore() as store:
        assert store.task(world.task_id).holder_session_id == world.source_id


def test_corruption_diagnostics_leave_source_intact(world: World, parallax_home: Path) -> None:
    from parallax.store.limits import DB_FILENAME

    db = parallax_home / DB_FILENAME
    # Fixture has closed all writers; never delete an active database's sidecars.
    original = b"damaged database for manual recovery"
    db.write_bytes(original)
    result = world.invoke("doctor", "--share")
    assert result.exit_code == 2
    report = json.loads(result.stdout)
    assert report["store_available"] is False and report["store_exists"] is True
    assert "cannot be reconstructed" in report["recovery"]
    assert str(db) not in result.output and "private goal" not in result.output
    assert db.read_bytes() == original


def test_doctor_refuses_a_dangling_database_symlink(world: World, parallax_home: Path) -> None:
    from parallax.store.limits import DB_FILENAME

    database = parallax_home / DB_FILENAME
    database.unlink()
    missing = parallax_home / "missing-database"
    try:
        database.symlink_to(missing)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    result = world.invoke("doctor", "--share")
    assert result.exit_code == 2, result.output
    assert json.loads(result.stdout)["store_exists"] is True
    assert database.is_symlink() and not missing.exists()


def test_doctor_before_setup_reports_no_store_instead_of_damage(
    world: World, parallax_home: Path
) -> None:
    from parallax.store.limits import DB_FILENAME

    (parallax_home / DB_FILENAME).unlink()
    for sidecar in parallax_home.glob(f"{DB_FILENAME}-*"):
        sidecar.unlink()
    result = world.invoke("doctor", "--share")
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert report["status"] == "no_store_yet" and report["store_exists"] is False
    assert "parallax setup" in report["next_step"]
    assert "damaged" not in result.stdout and "recovery" not in report
    assert not (parallax_home / DB_FILENAME).exists()  # doctor stays read-only


@pytest.mark.parametrize("yes", [False, True])
def test_failed_takeover_emits_no_delivery_on_stdout(
    world: World, monkeypatch: pytest.MonkeyPatch, yes: bool
) -> None:
    original = SqliteLedgerStore.take_over

    def stale(store: SqliteLedgerStore, request: Any) -> Any:
        with SqliteLedgerStore() as other:
            other.commit_checkpoint(replace(world.checkpoint, checkpoint_id=""))
        return original(store, request)

    monkeypatch.setattr(SqliteLedgerStore, "take_over", stale)
    result = world.invoke(
        "resume",
        "--session",
        world.successor_id,
        "--allow-field",
        "goal",
        *(["--yes"] if yes else []),
        input="y\n",
    )
    assert result.exit_code == 4, result.output
    assert not result.stdout
    with SqliteLedgerStore() as store:
        assert not store.handoffs(world.task_id)


def test_withdrawn_approval_during_confirmation_requires_new_run(
    world: World, parallax_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = parallax_home / "delivery.toml"
    path.write_text(
        '[[approvals]]\nadapter="fixture"\nadapter_version="1"\nprovider="local"\npoint="cli"\nfields=["goal"]\n'
    )
    path.chmod(0o600)

    def confirm(*args: Any, **kwargs: Any) -> bool:
        path.unlink()
        return True

    monkeypatch.setattr("parallax.cli.typer.confirm", confirm)
    result = world.invoke("resume", "--session", world.successor_id)
    assert result.exit_code == 4, result.output
    assert not result.stdout
    with SqliteLedgerStore() as store:
        assert not store.handoffs(world.task_id)


def test_invalid_successor_does_not_consume_shared_warning(
    world: World, parallax_home: Path
) -> None:
    with SqliteLedgerStore() as store:
        wt = store.session(world.successor_id).worktree_id
        store.refresh_worktree(wt, str(world.repo.path), True)
        other, _ = store.start_task(store.task(world.task_id).repo_id, "other")
        session = store.open_session(other.task_id, "fixture", "1", "other-task", wt, None, None)
    result = world.invoke("resume", "--session", session.session_id, "--yes")
    assert result.exit_code == 2
    assert not (parallax_home / f"shared-warning-{session.session_id}").exists()
    assert not result.stdout


def test_resume_selection_failure_reports_committed_takeover(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.contracts.store import StoreError

    def fail(*args: Any, **kwargs: Any) -> None:
        raise StoreError("fixture selection failure")

    monkeypatch.setattr(identity, "select_task", fail)
    result = world.invoke(
        "resume", "--session", world.successor_id, "--yes", "--allow-field", "goal"
    )
    assert result.exit_code == 3, result.output
    assert "private goal" in result.stdout and "Takeover committed" in result.stderr
    with SqliteLedgerStore() as store:
        assert store.task(world.task_id).holder_session_id == world.successor_id
        assert len(store.handoffs(world.task_id)) == 1


def test_start_selection_failure_reports_committed_task(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.contracts.store import StoreError

    def fail(*args: Any, **kwargs: Any) -> None:
        raise StoreError("fixture selection failure")

    monkeypatch.setattr(identity, "select_task", fail)
    result = world.invoke("task", "start", "created despite metadata failure")
    assert result.exit_code == 3
    assert "Task creation committed" in result.stderr
    with SqliteLedgerStore() as store:
        repo_id = store.task(world.task_id).repo_id
        created = [
            t for t in store.tasks(repo_id) if t.initial_goal == "created despite metadata failure"
        ]
        assert len(created) == 1 and created[0].task_id in result.stderr
