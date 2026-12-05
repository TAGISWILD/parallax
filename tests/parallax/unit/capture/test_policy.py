"""P1 S05: capture policy, exclusion, command minimisation, path handling."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from parallax.capture.policy import (
    PathPolicy,
    apply_policy,
    encode_scope,
    glob_match,
    load_policy,
    load_token_key,
    minimise_command,
    probe_case_sensitive,
)
from parallax.contracts.digest import sha256_hex
from parallax.contracts.policy import DEFAULT_ALLOWED_FIELDS, DEFAULT_EXCLUDE_GLOBS, CapturePolicy

KEY = b"k" * 32


def paths(root: Path, *, case_sensitive: bool = True, hide: bool = True) -> PathPolicy:
    return PathPolicy(root, CapturePolicy(hide_excluded_paths=hide), case_sensitive, KEY)


# ------------------------------------------------------------------------- globs


@pytest.mark.parametrize(
    ("rel", "excluded"),
    [
        (".env", True),
        ("config/.env", True),
        (".env.local", True),
        (".env.production.local", True),
        (".envrc", False),
        ("env.py", False),
        ("certs/server.pem", True),
        ("server.pem", True),
        ("deploy/prod.key", True),
        ("keyboard.py", False),
        ("home/.ssh/id_ed25519", True),
        ("src/identity.py", False),
        ("secrets/token.txt", True),
        ("app/secrets/nested/x", True),
        ("app/secretsauce.py", False),
        ("src/app.py", False),
    ],
)
def test_default_exclusions(tmp_path: Path, rel: str, excluded: bool) -> None:
    assert paths(tmp_path).is_excluded(rel) is excluded


def test_case_insensitive_filesystem_matches_any_case(tmp_path: Path) -> None:
    insensitive = paths(tmp_path, case_sensitive=False)
    sensitive = paths(tmp_path, case_sensitive=True)
    assert insensitive.is_excluded("Config/.ENV")
    assert insensitive.is_excluded("certs/SERVER.PEM")
    assert not sensitive.is_excluded("certs/SERVER.PEM")
    assert insensitive.token("A/.Env") == insensitive.token("a/.env")
    assert sensitive.token("A/.Env") != sensitive.token("a/.env")


def test_glob_forms() -> None:
    assert glob_match("a/b/c.txt", "**/*.txt")
    assert glob_match("c.txt", "**/*.txt")
    assert glob_match("build/x/y", "build/**")
    assert not glob_match("src/build/x", "build/**")
    assert glob_match("a/x.py", "a/?.py")
    assert not glob_match("a/xy.py", "a/?.py")


# ------------------------------------------------------------------------- paths


def test_relativise(tmp_path: Path) -> None:
    p = paths(tmp_path)
    assert p.relativise(str(tmp_path / "src" / "app.py")) == "src/app.py"
    assert p.relativise("src/app.py") == "src/app.py"
    assert p.relativise(str(tmp_path)) == "."
    assert p.relativise(str(tmp_path.parent / "elsewhere.py")) is None
    assert p.relativise(str(tmp_path / ".." / tmp_path.name / "x.py")) == "x.py"


def test_relativise_never_lowercases(tmp_path: Path) -> None:
    p = paths(tmp_path, case_sensitive=False)
    rel = p.relativise(str(tmp_path).upper() + os.sep + "Src" + os.sep + "App.py")
    assert rel == "Src/App.py"


def test_excluded_paths_become_tokens(tmp_path: Path) -> None:
    hidden = paths(tmp_path).present(str(tmp_path / ".env"))
    assert hidden[0] is None and hidden[1] is not None and hidden[1].startswith("tok:")
    assert hidden[2] is True
    assert ".env" not in hidden[1]
    shown = paths(tmp_path, hide=False).present(str(tmp_path / ".env"))
    assert shown == (".env", None, True)
    assert paths(tmp_path).present("src/app.py") == ("src/app.py", None, False)


def test_tokens_are_stable_and_keyed(tmp_path: Path) -> None:
    a = paths(tmp_path).token("secrets/x")
    assert a == paths(tmp_path).token("secrets/x")
    other = PathPolicy(tmp_path, CapturePolicy(), True, b"z" * 32).token("secrets/x")
    assert a != other


def test_outside_root_paths_are_tokenised(tmp_path: Path) -> None:
    path, token, excluded = paths(tmp_path).present("/etc/passwd")
    assert path is None and token is not None and excluded


def test_token_key_is_created_once_and_private(tmp_path: Path) -> None:
    first = load_token_key(tmp_path)
    assert len(first) == 32 and load_token_key(tmp_path) == first
    if sys.platform != "win32":
        assert (tmp_path / "path-token.key").stat().st_mode & 0o077 == 0


def test_case_probe_matches_reality(tmp_path: Path) -> None:
    probe_dir = tmp_path / "Probe"
    probe_dir.mkdir()
    twin_exists = (tmp_path / "pROBE").exists()
    assert probe_case_sensitive(probe_dir) is (not twin_exists)


# ---------------------------------------------------------------------- commands


@pytest.mark.parametrize(
    ("command", "program", "scope"),
    [
        ("pytest tests/unit/test_x.py -k fast", "pytest", ("tests/unit/test_x.py",)),
        ("pytest", "pytest", ()),
        ("python -m pytest tests/a.py::test_b -q", "python", ("tests/a.py",)),
        ("python3 -X dev -m unittest", "python3", ()),
        ("uv run pytest tests", "uv", ()),
        ("uv run pytest tests/", "uv", ("tests/",)),
        ("go test ./pkg/...", "go", ("./pkg/...",)),
        ("cargo test --release", "cargo", ()),
        ("npm test", "npm", ()),
        ("npm run test:unit", "npm", ()),
        ("npm run build", "npm", None),
        ("make check", "make", ()),
        ("ls -la", "ls", None),
        ("cd sub && pytest tests/test_y.py", "cd", ("tests/test_y.py",)),
        ("C:\\Python\\python.exe -m pytest", "python", ()),
        ("git commit -m 'pytest'", "git", None),
        ("bash -lc 'pytest tests/test_app.py'", "pytest", ("tests/test_app.py",)),
        ("sh -c 'ls -la'", "ls", None),
    ],
)
def test_command_minimisation(command: str, program: str, scope: tuple[str, ...] | None) -> None:
    summary = minimise_command(command)
    assert summary.program == program
    assert summary.test_scope == scope
    assert summary.command_digest == sha256_hex(command)


@pytest.mark.parametrize(
    "command",
    [
        "API_TOKEN=sk-live-123 pytest tests/test_api.py",
        "env SECRET=hunter2 -i curl https://x.invalid -H 'Authorization: Bearer abc'",
        "curl -u admin:hunter2 https://x.invalid",
        "mysql --password=hunter2 -e 'select 1'",
    ],
)
def test_secrets_in_commands_never_survive(command: str) -> None:
    summary = minimise_command(command)
    visible = summary.program + " ".join(summary.test_scope or ())
    for secret in ("sk-live-123", "hunter2", "abc", "admin", "SECRET", "API_TOKEN"):
        assert secret not in visible
    assert summary.program in ("pytest", "curl", "mysql")


def test_list_commands_are_supported() -> None:
    summary = minimise_command(["bash", "-lc", "SECRET=x pytest tests/x.py"])
    assert summary.program == "pytest"
    assert summary.test_scope == ("tests/x.py",)


def test_unbalanced_quotes_do_not_crash() -> None:
    assert minimise_command("echo 'oops").program == "echo"


# ------------------------------------------------------------------- application


def test_apply_policy_allowlists_and_hides(tmp_path: Path) -> None:
    fields = {
        "tool": "Edit",
        "target_path": str(tmp_path / "config" / ".env.local"),
        "command": "rm -rf /",
        "prompt": "my secret prompt",
        "exit_code": 0,
        "nested": {"a": 1},
    }
    out = apply_policy(fields, paths(tmp_path))
    assert set(out) == {"tool", "target_path", "exit_code"}
    assert isinstance(out["target_path"], str) and out["target_path"].startswith("tok:")


def test_apply_policy_scopes(tmp_path: Path) -> None:
    scope = encode_scope(("tests/a.py", "secrets/b.py"))
    out = apply_policy({"test_scope": scope}, paths(tmp_path))
    first, second = str(out["test_scope"]).split("\n")
    assert first == "tests/a.py" and second.startswith("tok:")
    assert apply_policy({"test_scope": encode_scope(())}, paths(tmp_path)) == {"test_scope": "."}


def test_apply_policy_respects_narrowed_allowlist(tmp_path: Path) -> None:
    narrow = PathPolicy(tmp_path, CapturePolicy(allowed_fields=frozenset({"tool"})), True, KEY)
    assert apply_policy({"tool": "Bash", "exit_code": 1}, narrow) == {"tool": "Bash"}


# ---------------------------------------------------------------- configuration


def test_load_policy_defaults(tmp_path: Path) -> None:
    policy = load_policy(tmp_path)
    assert policy.allowed_fields == DEFAULT_ALLOWED_FIELDS
    assert policy.exclude_globs == DEFAULT_EXCLUDE_GLOBS
    assert policy.store_request_text is False


def test_load_policy_from_pyproject(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        "[tool.prism]\n"
        'parallax_exclude = ["data/**"]\n'
        'parallax_capture_fields = ["tool", "program", "made_up_field"]\n'
        "parallax_store_request_text = true\n"
        "parallax_max_entry_bytes = 1024\n"
    )
    policy = load_policy(tmp_path)
    assert policy.exclude_globs[-1] == "data/**"
    assert set(DEFAULT_EXCLUDE_GLOBS) <= set(policy.exclude_globs)  # defaults never removed
    assert policy.allowed_fields == frozenset({"tool", "program"})  # cannot widen
    assert policy.store_request_text is True
    assert policy.max_entry_bytes == 1024


@pytest.mark.parametrize(
    "line",
    [
        "parallax_exclude = 'x'",
        "parallax_store_request_text = 'yes'",
        "parallax_scan_budget_ms = 0",
        "parallax_capture_fields = 'tool'",
    ],
)
def test_load_policy_rejects_bad_values(tmp_path: Path, line: str) -> None:
    (tmp_path / "pyproject.toml").write_text(f"[tool.prism]\n{line}\n")
    with pytest.raises(ValueError):
        load_policy(tmp_path)
