"""`parallax setup`: plan, apply, idempotence and safety, all inside a fake home."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from parallax import cli
from parallax.installer import (
    CONSENT_FILE,
    Env,
    Options,
    apply_plan,
    build_plan,
    load_consent,
    self_test,
    server_spec,
)
from tests.parallax.gitrepo import GitRepo

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

CODEX_ORIGINAL = """\
model = "gpt"

[mcp_servers.linear]
command = "linear-mcp"

[projects."/Users/x/repo"]
trust_level = "trusted"
"""


class Runner:
    def __init__(self) -> None:
        self.calls: list[tuple[list[str], Path | None]] = []

    def __call__(self, argv: Sequence[str], cwd: Path | None) -> subprocess.CompletedProcess[str]:
        self.calls.append((list(argv), cwd))
        return subprocess.CompletedProcess(list(argv), 0, "", "")


@pytest.fixture
def home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".codex").mkdir(parents=True)
    (home / ".codex" / "config.toml").write_text(CODEX_ORIGINAL)
    (home / ".claude.json").write_text(
        json.dumps({"numStartups": 3, "mcpServers": {"other": {"command": "x"}}})
    )
    shared = home / ".gemini" / "config"
    shared.mkdir(parents=True)
    (shared / "mcp_config.json").write_text('{"mcpServers": {}}')
    (home / ".gemini" / "antigravity").mkdir()
    (home / ".gemini" / "antigravity" / "mcp_config.json").write_text('{"mcpServers": {}}')
    (home / ".gemini" / "antigravity-ide").mkdir()
    (home / ".gemini" / "antigravity-ide" / "mcp_config.json").write_text('{"mcpServers": []}')
    return home


def env_for(home: Path, runner: Runner | None = None, which: dict[str, str] | None = None) -> Env:
    table = which or {}
    return Env(
        home=home,
        python=sys.executable,
        which=lambda name: table.get(name),
        run=runner or Runner(),
    )


def options(repo: Path, store: Path, **kw: Any) -> Options:
    return Options(repo=repo, store=store, **kw)


def snapshot(home: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for p in home.rglob("*") if p.is_file() and not p.is_symlink()}


def test_plan_lists_every_change_and_changes_nothing(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    before = snapshot(home)
    plan = build_plan(env_for(home), options(git_repo.path, tmp_path / "store"))
    keys = {s.key: s.action for s in plan.steps}
    assert keys["claude"] == "add" and keys["codex"] == "add"
    assert keys["antigravity"] == "add" and keys["antigravity-ide"] == "add"
    assert keys["register"] == "run" and keys["consent"] == "add"
    assert (
        keys["instructions:AGENTS.md"] == "add" and keys["context"] == "run" and "prism" not in keys
    )
    assert snapshot(home) == before
    assert not (tmp_path / "store").exists()
    assert not (git_repo.path / "AGENTS.md").exists()


def test_apply_configures_everything_and_is_idempotent(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    store = tmp_path / "store"
    env = env_for(home)
    opts = options(git_repo.path, store)
    result = apply_plan(build_plan(env, opts), env, opts, "t1")
    assert not result.failed, result.failed
    spec = server_spec(sys.executable, store)
    assert spec["args"][:2] == ["-I", "-m"]

    claude = json.loads((home / ".claude.json").read_text())
    assert claude["numStartups"] == 3 and claude["mcpServers"]["other"] == {"command": "x"}
    assert claude["mcpServers"]["parallax"]["command"] == sys.executable

    codex_text = (home / ".codex" / "config.toml").read_text()
    codex = tomllib.loads(codex_text)
    assert codex["model"] == "gpt" and codex["mcp_servers"]["linear"]["command"] == "linear-mcp"
    assert codex["projects"]["/Users/x/repo"]["trust_level"] == "trusted"
    assert codex["mcp_servers"]["parallax"]["env"]["PARALLAX_HOME"] == str(store)

    link = home / ".gemini" / "antigravity" / "mcp_config.json"
    assert link.is_file()
    shared = home / ".gemini/config/mcp_config.json"
    assert "parallax" in json.loads(shared.read_text())["mcpServers"]
    ide = json.loads((home / ".gemini" / "antigravity-ide" / "mcp_config.json").read_text())
    assert ide["mcpServers"]["parallax"]["args"][0] == "-I"  # the empty-list form was repaired

    agents = (git_repo.path / "AGENTS.md").read_text()
    assert "parallax_understanding_save" in agents and agents.count("parallax-managed:start") == 1
    assert (git_repo.path / "CLAUDE.md").exists()
    assert load_consent(store) == {"claude_code", "codex", "antigravity"}
    if sys.platform != "win32":
        assert oct((store / CONSENT_FILE).stat().st_mode & 0o777) == "0o600"
    assert any(
        json.loads(p.read_text()).get("numStartups") == 3
        for p in result.backup_dir.iterdir()
        if p.read_text().lstrip().startswith("{")
    )
    assert result.self_test is not None and result.self_test["ok"], result.self_test
    assert result.self_test["registered"] is True

    again = build_plan(env, opts)
    assert [s.key for s in again.changes] == [
        "register",
        "context",
    ]  # both safely refresh local metadata
    assert all(s.action in {"unchanged", "skip", "run"} for s in again.steps)


def test_existing_project_instructions_are_preserved(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    (git_repo.path / "AGENTS.md").write_text("# Team rules\n\nNo co-authors.\n")
    env, opts = env_for(home), options(git_repo.path, tmp_path / "store")
    apply_plan(build_plan(env, opts), env, opts, "t1")
    apply_plan(build_plan(env, opts), env, opts, "t2")
    text = (git_repo.path / "AGENTS.md").read_text()
    assert text.startswith("# Team rules\n\nNo co-authors.\n")
    assert text.count("parallax-managed:start") == 1


def test_unmanaged_codex_entry_is_a_conflict_until_replacement_is_requested(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    config = home / ".codex" / "config.toml"
    config.write_text(
        CODEX_ORIGINAL
        + '\n[mcp_servers.parallax]\ncommand = "/old/python"\nargs = ["-m", "x"]\n\n'
        + '[mcp_servers.parallax.env]\nPARALLAX = "1"\n\n[tui]\ntheme = "dark"\n'
    )
    env = env_for(home)
    plan = build_plan(env, options(git_repo.path, tmp_path / "store"))
    assert [s.key for s in plan.conflicts] == ["codex"]
    with pytest.raises(RuntimeError):
        apply_plan(plan, env, options(git_repo.path, tmp_path / "store"), "t")
    assert "/old/python" in config.read_text()  # nothing changed

    opts = options(git_repo.path, tmp_path / "store", replace_existing=True)
    apply_plan(build_plan(env, opts), env, opts, "t")
    parsed = tomllib.loads(config.read_text())
    assert parsed["mcp_servers"]["parallax"]["command"] == sys.executable
    assert parsed["tui"]["theme"] == "dark" and parsed["mcp_servers"]["linear"]
    assert "/old/python" not in config.read_text()


def test_claude_cli_is_used_when_present(home: Path, git_repo: GitRepo, tmp_path: Path) -> None:
    runner = Runner()
    env = env_for(home, runner, {"claude": "/bin/claude"})
    opts = options(git_repo.path, tmp_path / "store", apps=frozenset({"claude"}))
    apply_plan(build_plan(env, opts), env, opts, "t")
    argv = runner.calls[0][0]
    assert argv[:6] == ["/bin/claude", "mcp", "add", "-s", "user", "parallax"]
    assert argv[argv.index("--") + 1 :] == [
        sys.executable,
        "-I",
        "-m",
        "parallax.understanding.mcp_server",
    ]


def test_native_context_never_invokes_installed_prism(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    runner = Runner()
    env = env_for(home, runner, {"prism": "/bin/prism"})
    opts = options(git_repo.path, tmp_path / "store", apps=frozenset())
    result = apply_plan(build_plan(env, opts), env, opts, "t")
    assert not result.failed
    assert not runner.calls
    assert list((opts.store / "repository-context").glob("*.json"))


def test_warnings_for_temporary_python_and_old_capture_hooks(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    (home / ".codex" / "hooks.json").write_text('{"cmd": "/other/python capture_hook.py"}')
    env = Env(
        home=home, python="/Users/x/.cache/uv/archive-v0/abc/bin/python", which=lambda _n: None
    )
    plan = build_plan(env, options(git_repo.path, tmp_path / "store"))
    text = " ".join(plan.warnings)
    assert "temporary environment" in text and "capture hook" in text


@pytest.mark.skipif(sys.platform == "win32", reason="POSIX mode bits do not model Windows ACLs")
def test_consent_file_with_loose_permissions_is_ignored(tmp_path: Path) -> None:
    path = tmp_path / CONSENT_FILE
    path.write_text('[understanding_sharing]\nadapters = ["codex"]\n')
    path.chmod(0o644)
    assert load_consent(tmp_path) == set()
    path.chmod(0o600)
    assert load_consent(tmp_path) == {"codex"}


def test_self_test_reports_a_broken_server(tmp_path: Path) -> None:
    broken = {"command": sys.executable, "args": ["-I", "-c", "import sys; sys.exit(3)"], "env": {}}
    assert self_test(broken, None)["ok"] is False


def test_cli_setup_without_yes_only_prints_the_plan(
    home: Path,
    git_repo: GitRepo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("HOME", str(home))
    before = snapshot(home)
    # Works while Parallax is still disabled: setup is how it gets enabled.
    code = cli.main(
        ["--cwd", str(git_repo.path), "setup", "--store", str(tmp_path / "s"), "--json"]
    )
    assert code == 0
    data = json.loads(capsys.readouterr().out)
    assert data["applied"] is False and any(s["action"] == "add" for s in data["steps"])
    assert snapshot(home) == before
    assert os.environ.get("PARALLAX") is None


def test_native_context_preserves_existing_prism_index(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    runner = Runner()
    env = env_for(home, runner, {"prism": "/private/venv/bin/prism"})
    path = git_repo.write(".aicontext/manifest.json", '{"existing": true}')
    before = path.read_bytes()
    opts = options(git_repo.path, tmp_path / "store", apps=frozenset())
    plan = build_plan(env, opts)
    result = apply_plan(plan, env, opts, "native-context")
    assert not result.failed
    assert not runner.calls
    assert path.read_bytes() == before
    assert not any("PRISM integrations" in w for w in plan.warnings)


def test_installer_preserves_a_supported_shared_config_symlink(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    link = home / ".gemini/antigravity/mcp_config.json"
    shared = home / ".gemini/config/mcp_config.json"
    link.unlink()
    try:
        link.symlink_to(shared)
    except OSError as exc:
        pytest.skip(f"symlink creation unavailable: {exc}")
    env = env_for(home)
    opts = options(git_repo.path, tmp_path / "store")
    result = apply_plan(build_plan(env, opts), env, opts, "symlink")
    assert not result.failed, result.failed
    assert link.is_symlink()
    assert "parallax" in json.loads(shared.read_text())["mcpServers"]


def test_backup_copies_inside_backup_directory_before_live_config_changes(tmp_path: Path) -> None:
    from parallax.installer import _backup

    # On Windows this is a drive-qualified path: joining it directly onto the
    # backup directory used to discard that directory and copy onto itself.
    source = tmp_path / "home" / "config.json"
    source.parent.mkdir()
    source.write_text('{"existing": true}', encoding="utf-8")
    backup_dir = tmp_path / "backups"
    _backup(source.absolute(), backup_dir)
    backups = list(backup_dir.iterdir())
    assert len(backups) == 1
    backup = backups[0]
    assert backup.resolve().parent == backup_dir.resolve()
    assert backup.read_bytes() == source.read_bytes()
    source.write_text('{"updated": true}', encoding="utf-8")
    assert backup.read_text(encoding="utf-8") == '{"existing": true}'
    # Identically named configs in different app folders must not collide.
    second = tmp_path / "other" / source.name
    second.parent.mkdir()
    second.write_text("second", encoding="utf-8")
    _backup(second, backup_dir)
    assert len(list(backup_dir.iterdir())) == 2


def _codex_parallax(home: Path) -> dict[str, Any]:
    parsed = tomllib.loads((home / ".codex" / "config.toml").read_text())
    entry: dict[str, Any] = parsed["mcp_servers"]["parallax"]
    return entry


def test_codex_tools_are_not_pre_approved_by_default(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    env = env_for(home)
    opts = options(git_repo.path, tmp_path / "store", apps=frozenset({"codex"}))
    plan = build_plan(env, opts)
    assert "NOT ask" not in plan.steps[0].detail
    assert not apply_plan(plan, env, opts, "t1").failed
    assert "default_tools_approval_mode" not in _codex_parallax(home)


def test_codex_pre_approval_is_opt_in_visible_idempotent_and_revocable(
    home: Path, git_repo: GitRepo, tmp_path: Path
) -> None:
    env = env_for(home)
    store = tmp_path / "store"
    on = options(git_repo.path, store, apps=frozenset({"codex"}), approve_codex_tools=True)
    plan = build_plan(env, on)
    assert "NOT ask before Parallax tool calls" in plan.steps[0].detail  # shown in the plan
    assert not apply_plan(plan, env, on, "t1").failed
    assert _codex_parallax(home)["default_tools_approval_mode"] == "approve"
    assert [s.action for s in build_plan(env, on).steps if s.key == "codex"] == ["unchanged"]

    off = options(git_repo.path, store, apps=frozenset({"codex"}))
    assert [s.action for s in build_plan(env, off).steps if s.key == "codex"] == ["update"]
    assert not apply_plan(build_plan(env, off), env, off, "t2").failed
    assert "default_tools_approval_mode" not in _codex_parallax(home)
    codex = tomllib.loads((home / ".codex" / "config.toml").read_text())
    assert codex["mcp_servers"]["linear"]["command"] == "linear-mcp"  # untouched


def test_restart_notice_names_only_configured_apps() -> None:
    from types import SimpleNamespace

    def step(key: str, app: str) -> Any:
        return SimpleNamespace(key=key, app=app)

    assert cli.restart_notice([]) is None
    assert cli.restart_notice([step("register", "Project"), step("consent", "Sharing")]) is None
    only = cli.restart_notice([step("codex", "Codex"), step("register", "Project")])
    assert only == "Next: start a NEW conversation in Codex so it loads the Parallax tools."
    two = cli.restart_notice([step("claude", "Claude Code"), step("codex", "Codex")])
    assert two is not None and "Claude Code and Codex" in two and "Antigravity" not in two
    three = cli.restart_notice(
        [step("claude", "Claude Code"), step("codex", "Codex"), step("antigravity", "Antigravity")]
    )
    assert three is not None and "Claude Code, Codex and Antigravity" in three
