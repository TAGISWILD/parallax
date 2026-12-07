"""Review of a1f78c5 on PR #21: OS-independent paths, checkpoint independence, and
configuration resolved from the caller's directory for explicit notes."""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

import pytest

from parallax.capture import notes as notes_mod
from parallax.capture.notes import NotesStore, _relative, redact
from parallax.capture.policy import PathPolicy
from parallax.contracts.policy import CapturePolicy
from parallax.store.errors import StoreBusyError
from tests.parallax.unit.capture.conftest import Capture

KEY = b"k" * 32
PRIVATE = (*CapturePolicy().exclude_globs, "private/**")


def _policy(root: str, case_sensitive: bool = True) -> PathPolicy:
    # Path(root) keeps the root's spelling on any OS; _relative only uses str(root).
    return PathPolicy(Path(root), CapturePolicy(exclude_globs=PRIVATE), case_sensitive, KEY)


# ------------------------------------------------- [P1] separators on every OS


@pytest.mark.parametrize(
    ("root", "token", "expected"),
    [
        ("/srv/repo", r"private\customer files\x.txt", "private/customer files/x.txt"),
        ("/srv/repo", "/srv/repo/src/app.py", "src/app.py"),
        ("/srv/repo", r"/srv/repo\src\app.py", "src/app.py"),
        ("/srv/repo", "/srv/repo", "."),
        ("/srv/repo", "/srv/repository/x.py", None),
        ("/srv/repo", r"C:\Users\Jane\x.txt", None),
        ("/srv/repo", "../escape.txt", None),
        ("/srv/repo", "~/notes.txt", None),
        ("/srv/repo", r"\\server\share\x.txt", None),
        ("C:/work/repo", r"C:\work\repo\src\app.py", "src/app.py"),
        ("C:/work/repo", "/etc/passwd", None),
    ],
)
def test_relative_is_os_independent(root: str, token: str, expected: str | None) -> None:
    assert _relative(token, _policy(root)) == expected


def test_relative_follows_filesystem_case() -> None:
    assert (
        _relative(r"C:\WORK\Repo\src\App.py", _policy("C:/work/repo", case_sensitive=False))
        == "src/App.py"
    )
    assert _relative("/SRV/repo/x.py", _policy("/srv/repo", case_sensitive=True)) is None


@pytest.mark.parametrize(
    "text",
    [
        r"Touched private\customer success files\variant.txt today",
        r"Touched private\customer, success docs\fixture.txt",
        r"Touched /srv/repo\private\customer files\x.txt",
    ],
)
def test_backslash_excluded_paths_are_hidden_with_a_posix_root(text: str) -> None:
    out = redact(text, _policy(str(PurePosixPath("/srv/repo"))))
    assert out.text.startswith("Touched tok:") and out.text.count(" ") == 1
    for leak in ("customer", "success", "variant", "fixture", "files"):
        assert leak not in out.text


def test_windows_drive_path_is_outside_a_posix_worktree() -> None:
    out = redact(r"Read C:\Users\Jane\plan.txt first", _policy("/srv/repo"))
    assert out.text == "Read <outside path> first"


def test_forward_and_back_slashes_give_the_same_token() -> None:
    policy = _policy(str(PureWindowsPath("C:/work/repo")).replace("\\", "/"))
    a = redact("see private/a.txt", policy).text
    b = redact(r"see private\a.txt", policy).text
    assert a == b and "tok:" in a


def test_backslash_note_never_reaches_storage(capture: Capture) -> None:
    (capture.repo.path / "pyproject.toml").write_text(
        '[tool.prism]\nparallax_exclude = ["private/**"]\n'
    )
    from parallax.capture.ingest import ingest_hook

    message = "Touched private\\customer success files\\variant.txt\nNext: retry."
    payload = capture.payload("Stop", last_assistant_message=message)
    ingest_hook("Stop", payload, background=False, notes_enabled=True)
    with capture.store() as ledger:
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert "customer" not in stored and "variant" not in stored
    assert stored.endswith("\nNext: retry.")


# -------------------------------------- [P1] checkpoints never depend on the note


@pytest.mark.parametrize("error", [StoreBusyError("database is locked"), ValueError("bad")])
def test_note_failure_never_costs_the_checkpoint(
    capture: Capture, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    from parallax.capture.ingest import ingest_hook

    def fail(*_a: Any, **_k: Any) -> None:
        raise error

    monkeypatch.setattr(notes_mod.NotesStore, "add", fail)
    payload = capture.payload("StopFailure", last_assistant_message="private reasoning")
    payload["error"] = {"type": "rate_limit_error"}
    result = ingest_hook("StopFailure", payload, background=False, notes_enabled=True)
    assert result.status == "captured" and result.stored == 1
    assert result.checkpoint_id is not None
    with capture.store() as ledger:
        [session] = ledger.sessions(capture.task_id)
        [checkpoint] = ledger.checkpoints(session.session_id)
        assert checkpoint.checkpoint_id == result.checkpoint_id
        assert NotesStore(ledger).for_task(capture.task_id) == []
    log = (capture.root / "capture.log").read_text()
    assert f"StopFailure:note {type(error).__name__}" in log
    assert "private reasoning" not in log


# ------------------------------- [P2] explicit notes use the caller's configuration


@pytest.fixture
def nested(capture: Capture) -> Path:
    """A nested project whose own pyproject excludes private/**; the root has none."""
    service = capture.repo.path / "service"
    service.mkdir()
    (service / "pyproject.toml").write_text('[tool.prism]\nparallax_exclude = ["private/**"]\n')
    return service


def _cli(cwd: Path, *args: str) -> tuple[int, Any]:
    from typer.testing import CliRunner

    from parallax.cli import app

    result = CliRunner().invoke(app, ["--cwd", str(cwd), *args])
    try:
        return result.exit_code, json.loads(result.stdout)
    except ValueError:
        return result.exit_code, result.stdout + result.stderr


def test_cli_note_uses_nested_project_exclusions(
    capture: Capture, nested: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    code, added = _cli(nested, "note", "add", "Touched private/customer files/x.txt")
    assert code == 0
    assert (
        added["note"]["text"].startswith("Touched tok:") and "customer" not in added["note"]["text"]
    )
    code, root_note = _cli(capture.repo.path, "note", "add", "Touched private/customer files/x.txt")
    assert code == 0 and "private/customer" in root_note["note"]["text"]  # root has no exclusion


def test_mcp_note_uses_nested_project_exclusions(
    capture: Capture, nested: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.cards.mcp_server import Server

    monkeypatch.setenv("PARALLAX", "1")
    server = Server(nested)
    reply = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {
                "name": "parallax_handoff_note",
                "arguments": {"text": "Touched private/customer files/x.txt"},
            },
        }
    )
    assert reply is not None and not reply["result"].get("isError")
    with capture.store() as ledger:
        [note] = NotesStore(ledger).for_task(capture.task_id)
    assert note.text.startswith("Touched tok:") and "customer" not in note.text


def test_automatic_and_explicit_notes_agree_in_a_nested_project(
    capture: Capture, nested: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.capture.ingest import ingest_hook

    monkeypatch.setenv("PARALLAX", "1")
    message = "Touched private/customer files/x.txt"
    payload = capture.payload("Stop", last_assistant_message=message)
    payload["cwd"] = str(nested)
    ingest_hook("Stop", payload, background=False, notes_enabled=True)
    _cli(nested, "note", "add", message)
    with capture.store() as ledger:
        texts = [n.text for n in NotesStore(ledger).for_task(capture.task_id)]
    assert len(texts) == 2 and texts[0] == texts[1] and texts[0].startswith("Touched tok:")
