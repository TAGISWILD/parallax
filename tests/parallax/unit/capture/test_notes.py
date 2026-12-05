"""D19 working notes: redaction, storage, opt-in capture, explicit notes, MCP."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from parallax.capture.notes import (
    NotesStore,
    add_explicit,
    agent_note_text,
    path_policy_for,
    redact,
)
from parallax.capture.policy import PathPolicy
from parallax.contracts.notes import MAX_NOTE_CHARS, NoteSource
from parallax.contracts.policy import CapturePolicy
from tests.parallax.unit.capture.conftest import Capture

KEY = b"k" * 32


def policy(root: Path, hide: bool = True) -> PathPolicy:
    return PathPolicy(root, CapturePolicy(hide_excluded_paths=hide), True, KEY)


# --------------------------------------------------------------------- redaction


@pytest.mark.parametrize(
    "secret",
    [
        "sk-proj-abcdefghijklmnop1234",
        "ghp_ABCDEFGHIJKLMNOPQRSTUVWX1234",
        "github_pat_11ABCDEFG0123456789_abcdef",
        "xoxb-1234567890-abcdefghij",
        "AKIAABCDEFGHIJKLMNOP",
        "AIzaSyA1234567890abcdefghijklmnopqrstuv",
        "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N",
    ],
)
def test_known_token_formats_are_redacted(tmp_path: Path, secret: str) -> None:
    out = redact(f"I used {secret} to call the API.", policy(tmp_path))
    assert secret not in out.text and out.redactions >= 1


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ("set DATABASE_PASSWORD=hunter22 in the shell", "hunter22"),
        ("config has api_key: 'abcd1234efgh'", "abcd1234efgh"),
        ("curl -H 'Authorization: Bearer abcdefghijklmnop.qrstu'", "abcdefghijklmnop"),
        ("clone https://alice:s3cretpw@git.example.invalid/repo", "s3cretpw"),
        (
            "-----BEGIN RSA PRIVATE KEY-----\nMIIBOgIBAAJBAK\n-----END RSA PRIVATE KEY-----",
            "MIIBOgIBAAJBAK",
        ),
    ],
)
def test_assigned_and_embedded_secrets(tmp_path: Path, text: str, leak: str) -> None:
    assert leak not in redact(text, policy(tmp_path)).text


def test_paths_inside_outside_and_excluded(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    text = (
        f"Edited {root / 'src' / 'app.py'} and read {tmp_path / 'other' / 'notes.txt'}; "
        "the secret lives in .env and config/.env.local, see src/app.py:12."
    )
    out = redact(text, policy(root))
    assert "src/app.py" in out.text
    assert str(root) not in out.text and str(tmp_path) not in out.text  # no home/user dirs
    assert "<outside path>" in out.text
    assert ".env" not in out.text and "tok:" in out.text
    assert out.redactions >= 4
    shown = redact("check .env", policy(root, hide=False)).text
    assert "<excluded path>" in shown


def test_urls_and_ordinary_words_survive(tmp_path: Path) -> None:
    text = (
        'Docs at "https://docs.example.invalid/guide/start?format=example.pem" '
        "and https://docs.example.invalid/(example.pem) explain the retry policy."
    )
    assert redact(text, policy(tmp_path)).text == text


def test_long_notes_keep_start_and_end(tmp_path: Path) -> None:
    text = "START " + "x" * 9000 + " NEXT STEP: update the login test"
    out = redact(text, policy(tmp_path))
    assert out.truncated and len(out.text) <= MAX_NOTE_CHARS
    assert out.text.startswith("START") and out.text.endswith("update the login test")
    assert out.original_chars == len(text)


def test_agent_note_text_only_from_stop_hooks() -> None:
    assert agent_note_text("Stop", {"last_assistant_message": "done"}) == "done"
    assert agent_note_text("StopFailure", {"last_assistant_message": "cut off"}) == "cut off"
    assert agent_note_text("PostToolUse", {"last_assistant_message": "x"}) is None
    assert agent_note_text("Stop", {"last_assistant_message": "  "}) is None
    assert agent_note_text("Stop", {"last_assistant_message": 5}) is None


# ---------------------------------------------------------------------- capture


def _stop(capture: Capture, message: str, hook: str = "Stop", **kw: Any) -> Any:
    from parallax.capture.ingest import ingest_hook

    payload = capture.payload(hook, last_assistant_message=message)
    if hook == "StopFailure":
        payload["error"] = {"type": "rate_limit_error"}
    return ingest_hook(hook, payload, policy=CapturePolicy(), background=False, **kw)


def _notes(capture: Capture) -> list[Any]:
    with capture.store() as ledger:
        return NotesStore(ledger).for_task(capture.task_id)


def test_agent_notes_are_off_by_default(capture: Capture) -> None:
    assert _stop(capture, "I changed the redirect; next update the test").status == "captured"
    assert _notes(capture) == []


def test_agent_notes_with_flag(capture: Capture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_NOTES", "1")
    _stop(capture, "Changed the redirect target. Next: update tests/test_login.py.")
    _stop(
        capture,
        f"Rate limited mid-way; token was sk-live-abcdefghijklmnop99 in {capture.repo.path / 'src' / 'app.py'}",
        hook="StopFailure",
    )
    newest, older = _notes(capture)
    assert (newest.hook, newest.source) == ("StopFailure", NoteSource.AGENT_LAST_MESSAGE)
    assert "sk-live" not in newest.text and "src/app.py" in newest.text
    assert str(capture.repo.path) not in newest.text and newest.redactions >= 2
    assert older.author == "claude_code" and older.session_id == newest.session_id
    assert "Next: update tests/test_login.py." in older.text


def test_explicit_flag_argument_overrides(capture: Capture) -> None:
    _stop(capture, "explicitly enabled", notes_enabled=True)
    assert [n.text for n in _notes(capture)] == ["explicitly enabled"]


def test_notes_are_immutable_and_need_text(capture: Capture) -> None:
    _stop(capture, "first", notes_enabled=True)
    with capture.store() as ledger:
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            ledger.conn.execute("UPDATE working_note SET text = 'changed'")
        reg_root = capture.repo.path
        assert add_explicit(ledger, reg_root, capture.task_id, "   ", "me") is None


def test_explicit_note_session_must_match_task(capture: Capture) -> None:
    from parallax.contracts.store import InvalidRecordError

    _stop(capture, "x", notes_enabled=True)
    with capture.store() as ledger:
        other, _ = ledger.start_task(ledger.task(capture.task_id).repo_id, "other task")
        session_id = ledger.sessions(capture.task_id)[0].session_id
        with pytest.raises(InvalidRecordError):
            add_explicit(ledger, capture.repo.path, other.task_id, "note", "me", session_id)
        note = add_explicit(ledger, capture.repo.path, capture.task_id, "note", "me", session_id)
        assert note is not None and note.source is NoteSource.EXPLICIT


def test_note_failure_never_breaks_capture(
    capture: Capture, monkeypatch: pytest.MonkeyPatch
) -> None:
    from parallax.capture import notes as notes_mod

    def boom(*_a: Any, **_k: Any) -> None:
        raise ValueError("note text must not be logged")

    monkeypatch.setattr(notes_mod.NotesStore, "add", boom)
    result = _stop(capture, "private reasoning", notes_enabled=True)
    assert result.status == "captured" and result.checkpoint_id is not None
    log = (capture.root / "capture.log").read_text()
    assert "Stop:note ValueError" in log and "private reasoning" not in log


# ------------------------------------------------------------------ CLI and MCP


def _cli(capture: Capture, *args: str) -> tuple[int, Any]:
    from typer.testing import CliRunner

    from parallax.cli import app

    result = CliRunner().invoke(app, ["--cwd", str(capture.repo.path), *args])
    try:
        return result.exit_code, json.loads(result.stdout)
    except ValueError:
        return result.exit_code, result.stdout + result.stderr


def test_cli_note_add_and_list(capture: Capture, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PARALLAX", "1")
    code, added = _cli(
        capture,
        "note",
        "add",
        "Tried a cookie fix; it broke SSO. Use the header approach.",
        "--author",
        "dev",
    )
    assert code == 0 and added["note"]["source"] == "explicit"
    code, listed = _cli(capture, "note", "list")
    assert [n["text"] for n in listed["notes"]] == [
        "Tried a cookie fix; it broke SSO. Use the header approach."
    ]
    code, _ = _cli(capture, "note", "add", "   ")
    assert code == 2


def test_mcp_handoff_note(capture: Capture, monkeypatch: pytest.MonkeyPatch) -> None:
    from parallax.cards.mcp_server import Server

    monkeypatch.setenv("PARALLAX", "1")
    server = Server(capture.repo.path)
    server.handle(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "antigravity"}},
        }
    )
    reply = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {
                "name": "parallax_handoff_note",
                "arguments": {"text": "Next: wire the retry wrapper"},
            },
        }
    )
    assert reply is not None and not reply["result"].get("isError")
    [note] = _notes(capture)
    assert note.author == "agent:antigravity" and note.session_id is None
    bad = server.handle(
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "parallax_handoff_note", "arguments": {"text": ""}},
        }
    )
    assert bad is not None and bad["result"]["isError"]


def test_path_policy_for_uses_store_key(capture: Capture) -> None:
    with capture.store() as ledger:
        a = path_policy_for(capture.repo.path, ledger).token(".env")
        b = path_policy_for(capture.repo.path, ledger).token(".env")
    assert a == b and a.startswith("tok:")


# --------------------------------------------- review of d96abb3: values and paths with spaces


def _spaced_root(tmp_path: Path) -> tuple[Path, PathPolicy]:
    root = tmp_path / "repo dir"
    (root / "private files").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "docs" / "user guide.md").write_text("x")
    excluded = (*CapturePolicy().exclude_globs, "private files/**")
    return root, PathPolicy(root, CapturePolicy(exclude_globs=excluded), True, KEY)


@pytest.mark.parametrize(
    ("text", "leak"),
    [
        ('password="example fixture only"', "fixture only"),
        ("secret: 'two words here'", "two words"),
        ('"db_password": "correct horse battery"', "horse battery"),
        ("API_KEY = 'a b c d'", "a b c d"),
    ],
)
def test_quoted_secret_values_with_spaces(tmp_path: Path, text: str, leak: str) -> None:
    out = redact(text, policy(tmp_path))
    assert leak not in out.text and "<redacted>" in out.text and out.redactions == 1


@pytest.mark.parametrize(
    "text",
    [
        'see "private files/sample.txt"',
        "see private files/sample.txt now",
        "see `private files/sample.txt:12`",
    ],
)
def test_excluded_paths_with_spaces(tmp_path: Path, text: str) -> None:
    _root, spaced = _spaced_root(tmp_path)
    out = redact(text, spaced)
    assert "private" not in out.text and "sample.txt" not in out.text and "tok:" in out.text


def test_quoted_absolute_outside_path_leaves_no_fragment(tmp_path: Path) -> None:
    _root, spaced = _spaced_root(tmp_path)
    outside = tmp_path / "Jane Doe" / "notes" / "plan.txt"
    out = redact(f'read "{outside}" first', spaced)
    assert out.text == 'read "<outside path>" first'


def test_worktree_root_with_spaces_becomes_relative(tmp_path: Path) -> None:
    root, spaced = _spaced_root(tmp_path)
    out = redact(f"edited {root / 'src' / 'app.py'} and {root}", spaced)
    assert out.text == "edited src/app.py and ."
    assert "repo dir" not in out.text and str(tmp_path) not in out.text


def test_home_directory_with_spaces(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "Jane Doe"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    _root, spaced = _spaced_root(tmp_path)
    out = redact(f"my notes are in {home / 'notes' / 'plan.txt'}", spaced)
    assert "Jane" not in out.text and "Doe" not in out.text and "<outside path>" in out.text


def test_prose_is_not_swallowed_by_extension(tmp_path: Path) -> None:
    _root, spaced = _spaced_root(tmp_path)
    out = redact("the secret lives in .env and config/.env.local, see docs.", spaced)
    assert out.text.startswith("the secret lives in tok:") and " and tok:" in out.text
    assert out.text.endswith(", see docs.")


def test_existing_path_with_spaces_is_kept_whole(tmp_path: Path) -> None:
    _root, spaced = _spaced_root(tmp_path)
    text = "Updated docs/user guide.md with the new flow."
    assert redact(text, spaced).text == text


def test_quoted_secret_with_spaces_never_reaches_storage(capture: Capture) -> None:
    _stop(capture, 'Set password="example fixture only" in the test env.', notes_enabled=True)
    with capture.store() as ledger:
        stored = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert stored == ["Set password=<redacted> in the test env."]


def test_excluded_standalone_filenames_never_reach_storage(capture: Capture) -> None:
    root = capture.repo.path
    (root / "pyproject.toml").write_text('[tool.prism]\nparallax_exclude = ["local-fixture"]\n')
    with capture.store() as ledger:
        paths = path_policy_for(root, ledger)
        add_explicit(
            ledger,
            root,
            capture.task_id,
            "Compared (example.pem), local-fixture, and public.txt.",
            "local user",
        )
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert stored == (
        f"Compared ({paths.token('example.pem')}), {paths.token('local-fixture')}, and public.txt."
    )


def test_excluded_standalone_filenames_with_spaces_never_reach_storage(capture: Capture) -> None:
    root = capture.repo.path
    default_name = "example  fixture.pem"
    custom_name = "local fixture.txt"
    (root / default_name).touch()
    (root / "pyproject.toml").write_text(f'[tool.prism]\nparallax_exclude = ["{custom_name}"]\n')
    with capture.store() as ledger:
        paths = path_policy_for(root, ledger)
        add_explicit(
            ledger,
            root,
            capture.task_id,
            f"Compared ({default_name}), {custom_name}, and public notes.txt.",
            "local user",
        )
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert stored == (
        f"Compared ({paths.token(default_name)}), {paths.token(custom_name)}, and public notes.txt."
    )


def test_deleted_delimited_filename_never_reaches_storage(capture: Capture) -> None:
    root = capture.repo.path
    filename = "example  fixture (old).pem"
    deleted = root / filename
    deleted.touch()
    deleted.unlink()
    with capture.store() as ledger:
        token = path_policy_for(root, ledger).token(filename)
        add_explicit(
            ledger,
            root,
            capture.task_id,
            f"Removed \"{filename}\", '{filename}', `{filename}`, and ({filename}).",
            "local user",
        )
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert stored == f"Removed \"{token}\", '{token}', `{token}`, and ({token})."


def test_excluded_path_with_spaces_never_reaches_storage(capture: Capture) -> None:
    (capture.repo.path / "pyproject.toml").write_text(
        '[tool.prism]\nparallax_exclude = ["private files/**"]\n'
    )
    from parallax.capture.ingest import ingest_hook

    payload = capture.payload(
        "Stop",
        last_assistant_message='Read "private files/sample.txt" and private files/other.txt.',
    )
    ingest_hook("Stop", payload, background=False, notes_enabled=True)
    with capture.store() as ledger:
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert "private" not in stored and "sample.txt" not in stored and "other.txt" not in stored


# ----------------------------------------- review of 4f250b2: escapes and excluded dirs


@pytest.mark.parametrize(
    "text",
    [
        'password="example \\"quoted\\" fixture-suffix"',
        "secret: 'it's fixture-suffix'",
        "secret: 'it's fixture-suffix'",
        'password="never closed fixture-suffix',
        "api_key = 'unterminated fixture-suffix\nnext line stays",
    ],
)
def test_quoted_values_with_escapes_and_open_quotes(tmp_path: Path, text: str) -> None:
    out = redact(text, policy(tmp_path))
    assert "fixture-suffix" not in out.text and "<redacted>" in out.text


def test_open_quote_redacts_only_to_end_of_line(tmp_path: Path) -> None:
    out = redact("api_key = 'unterminated value\nnext line stays", policy(tmp_path))
    assert out.text == "api_key = <redacted>\nnext line stays"


def _private_dir(tmp_path: Path) -> PathPolicy:
    root = tmp_path / "repo"
    (root / "docs").mkdir(parents=True)  # a real top-level folder, as in most repos
    excluded = (*CapturePolicy().exclude_globs, "private/**")
    return PathPolicy(root, CapturePolicy(exclude_globs=excluded), True, KEY)


@pytest.mark.parametrize(
    "text",
    [
        "Touched private/customer files/fixture.txt today",
        "Touched private/customer files/deep dir/fixture.txt.",
        "Touched private/a b/c d/e f/fixture.txt",
    ],
)
def test_missing_path_with_spaces_under_excluded_directory(tmp_path: Path, text: str) -> None:
    out = redact(text, _private_dir(tmp_path))
    assert "files" not in out.text and "fixture" not in out.text and "tok:" in out.text
    assert out.text.startswith("Touched tok:")


def test_excluded_dir_hides_rest_of_line_and_keeps_next_line(tmp_path: Path) -> None:
    text = "Touched private/x; and docs/readme.md\nNext: update docs/readme.md."
    out = redact(text, _private_dir(tmp_path))
    first, second = out.text.split("\n")
    assert first.startswith("Touched tok:") and first.count(" ") == 1
    assert second == "Next: update docs/readme.md." and out.redactions == 1


def test_escaped_secret_and_missing_excluded_path_never_reach_storage(capture: Capture) -> None:
    (capture.repo.path / "pyproject.toml").write_text(
        '[tool.prism]\nparallax_exclude = ["private/**"]\n'
    )
    from parallax.capture.ingest import ingest_hook

    message = 'password="example \\"quoted\\" fixture-suffix". Touched private/customer files/fixture.txt.'
    ingest_hook(
        "Stop",
        capture.payload("Stop", last_assistant_message=message),
        background=False,
        notes_enabled=True,
    )
    with capture.store() as ledger:
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert "fixture-suffix" not in stored and "files/fixture.txt" not in stored
    assert stored.startswith("password=<redacted>") and "tok:" in stored


# ------------------------------------------- recheck of 940b253: words between path parts


@pytest.mark.parametrize(
    "text",
    [
        "Touched private/customer success files/variant.txt today",
        "Touched private/q3 customer success files/variant.txt",
        r"Touched private\customer success files\variant.txt today",
        "Touched private/customer success files/ yesterday",
    ],
)
def test_words_between_excluded_dir_and_file_are_hidden(tmp_path: Path, text: str) -> None:
    out = redact(text, _private_dir(tmp_path))
    for leak in ("customer", "success", "files", "variant"):
        assert leak not in out.text
    assert out.text.startswith("Touched tok:") and out.redactions == 1


@pytest.mark.parametrize(
    "text",
    [
        "Touched private/customer, success docs/fixture.txt",  # recheck of 8696846
        "Touched private/customer. success; docs!/fixture.txt? done",
        "Touched private/x, then notes/plan.md",
        "Touched private/customer success. Then fixed it.",
        "Touched private/a (b) [c] {d} e:f/fixture.txt",
    ],
)
def test_punctuation_never_ends_an_excluded_dir(tmp_path: Path, text: str) -> None:
    """A comma, full stop or bracket can be part of a folder name, so nothing on the
    rest of the line survives an excluded directory."""
    out = redact(text, _private_dir(tmp_path))
    assert out.text.startswith("Touched tok:") and out.text.count(" ") == 1
    for leak in ("customer", "success", "fixture", "then", "plan.md", "b)"):
        assert leak not in out.text


def test_reviewed_gap_case_never_reaches_storage(capture: Capture) -> None:
    (capture.repo.path / "pyproject.toml").write_text(PRIVATE_EXCLUDED)
    from parallax.capture.ingest import ingest_hook

    message = "Touched private/customer success files/variant.txt before the limit.\nNext: retry."
    ingest_hook(
        "Stop",
        capture.payload("Stop", last_assistant_message=message),
        background=False,
        notes_enabled=True,
    )
    with capture.store() as ledger:
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert "success" not in stored and "variant" not in stored
    first, second = stored.split("\n")
    assert first.startswith("Touched tok:") and first.count(" ") == 1
    assert second == "Next: retry."


PRIVATE_EXCLUDED = '[tool.prism]\nparallax_exclude = ["private/**"]\n'


# --------------------------------------- recheck of 5539de2: a top-level folder name


@pytest.mark.parametrize(
    "text",
    [
        "Touched private/customer success docs/fixture.txt today",
        "Touched private/customer success /etc/fixture.txt",
    ],
)
def test_existing_top_level_folder_is_not_a_boundary(tmp_path: Path, text: str) -> None:
    out = redact(text, _private_dir(tmp_path))  # docs/ exists at the root
    assert "success" not in out.text and "fixture" not in out.text
    assert out.text.startswith("Touched tok:") and out.redactions == 1


@pytest.mark.parametrize(
    "text",
    ["Touched private/x and docs/readme.md", "Touched private/x then fixed docs/readme.md"],
)
def test_adjacent_unrelated_path_is_over_hidden(tmp_path: Path, text: str) -> None:
    """The deliberate trade-off: the rest of the line after an excluded directory is
    hidden, including unrelated paths. Following lines are kept."""
    out = redact(text, _private_dir(tmp_path))
    assert out.text == "Touched " + out.text.split(" ", 1)[1] and out.text.count(" ") == 1


def test_top_level_folder_case_never_reaches_storage(capture: Capture) -> None:
    (capture.repo.path / "pyproject.toml").write_text(PRIVATE_EXCLUDED)
    (capture.repo.path / "docs").mkdir()
    from parallax.capture.ingest import ingest_hook

    message = (
        "Touched private/customer success docs/fixture.txt and "
        "private/customer, success docs/fixture.txt before the limit.\nNext: retry."
    )
    ingest_hook(
        "Stop",
        capture.payload("Stop", last_assistant_message=message),
        background=False,
        notes_enabled=True,
    )
    with capture.store() as ledger:
        [stored] = [r[0] for r in ledger.conn.execute("SELECT text FROM working_note")]
    assert "success" not in stored and "fixture" not in stored
    first, second = stored.split("\n")
    assert first.startswith("Touched tok:") and first.count(" ") == 1
    assert second == "Next: retry."
