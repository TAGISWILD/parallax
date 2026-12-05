"""Step 2: automatic capture of app session logs and continuing from captured thinking."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from parallax.capture import identity
from parallax.installer import CONSENT_FILE
from parallax.store.sqlite import SqliteLedgerStore
from parallax.transcripts import read_claude_code, read_codex
from parallax.understanding.mcp_server import Server
from tests.parallax.gitrepo import GitRepo

CLAUDE_SESSION = "11111111-2222-4333-8444-555555555555"


def claude_line(
    kind: str, content: Any, *, sidechain: bool = False, at: str = "2026-12-05T10:00:00.000Z"
) -> str:
    return json.dumps(
        {
            "type": kind,
            "isSidechain": sidechain,
            "timestamp": at,
            "message": {"role": kind, "content": content},
        }
    )


def codex_line(
    payload: dict[str, Any], at: str = "2026-12-05T11:00:00.000Z", kind: str = "response_item"
) -> str:
    return json.dumps({"timestamp": at, "type": kind, "payload": payload})


CLAUDE_LOG = [
    json.dumps({"type": "queue-operation", "content": "ignored"}),
    claude_line("user", "Fix decode_cursor crashing on a missing cursor"),
    claude_line(
        "assistant",
        [
            {
                "type": "thinking",
                "thinking": "int(None) raises TypeError; the test wants 0 for a missing cursor. "
                "A broad try/except would hide malformed cursors, so guard None explicitly.",
                "signature": "x",
            }
        ],
        at="2026-12-05T10:00:01.000Z",
    ),
    claude_line(
        "assistant",
        [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "pytest -q"}}],
        at="2026-12-05T10:00:02.000Z",
    ),
    claude_line(
        "user",
        [
            {
                "type": "tool_result",
                "tool_use_id": "t1",
                "content": [{"type": "text", "text": "1 failed: TypeError"}],
            }
        ],
        at="2026-12-05T10:00:03.000Z",
    ),
    claude_line("assistant", [{"type": "text", "text": "sub-agent chatter"}], sidechain=True),
]


class App:
    def __init__(
        self, cwd: Path, name: str, version: str, environ: dict[str, str] | None = None
    ) -> None:
        self.server = Server(cwd, environ or {}, lambda _m: None, lambda: None)
        self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 0,
                "method": "initialize",
                "params": {"clientInfo": {"name": name, "version": version}, "capabilities": {}},
            }
        )

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        reply = self.server.handle(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": tool, "arguments": arguments},
            }
        )
        assert reply is not None
        body: dict[str, Any] = json.loads(reply["result"]["content"][0]["text"])
        body["_is_error"] = bool(reply["result"].get("isError"))
        return body


@pytest.fixture
def setup_env(
    git_repo: GitRepo, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[tuple[Path, Path]]:
    home = tmp_path / "home"
    (home / ".claude" / "projects" / "-repo").mkdir(parents=True)
    (home / ".codex" / "sessions" / "2026" / "12" / "05").mkdir(parents=True)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PARALLAX", "1")
    with SqliteLedgerStore() as ledger:
        identity.register(git_repo.path, ledger)
        consent = ledger.root / CONSENT_FILE
    consent.write_text(
        '[understanding_sharing]\nadapters = ["claude_code", "codex"]\n\n'
        '[transcript_capture]\nadapters = ["claude_code", "codex"]\n'
    )
    consent.chmod(0o600)
    yield git_repo.path, home


def write_lines(path: Path, lines: list[str], mode: str = "w") -> None:
    with path.open(mode, encoding="utf-8") as stream:
        stream.write("".join(line + "\n" for line in lines))


# ------------------------------------------------------------------- readers


def test_claude_reader_keeps_thinking_tools_and_skips_side_chains(tmp_path: Path) -> None:
    path = tmp_path / "s.jsonl"
    write_lines(path, CLAUDE_LOG)
    with path.open("a") as stream:
        stream.write('{"type": "assistant", "partial')  # still being written
    entries, next_line = read_claude_code(path)
    kinds = [(e.kind, e.tool) for e in entries]
    assert kinds == [
        ("user", None),
        ("thinking", None),
        ("tool_call", "Bash"),
        ("tool_result", "Bash"),
    ]
    assert "broad try/except" in entries[1].text
    assert next_line == len(CLAUDE_LOG)  # the partial line is read next time
    again, _ = read_claude_code(path, next_line)
    assert again == []


def test_codex_reader_keeps_reasoning_summaries_and_skips_injected_context(tmp_path: Path) -> None:
    path = tmp_path / "rollout-x.jsonl"
    write_lines(
        path,
        [
            codex_line({"id": "s"}, kind="session_meta"),
            codex_line(
                {
                    "type": "message",
                    "role": "developer",
                    "content": [{"type": "input_text", "text": "sys"}],
                }
            ),
            codex_line(
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "# AGENTS.md instructions ..."}],
                }
            ),
            codex_line(
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "continue the task"}],
                }
            ),
            codex_line(
                {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "Verify the failing test first."}],
                    "encrypted_content": "zzz",
                }
            ),
            codex_line(
                {"type": "custom_tool_call", "call_id": "c1", "name": "exec", "input": "pytest -q"}
            ),
            codex_line(
                {
                    "type": "custom_tool_call_output",
                    "call_id": "c1",
                    "output": [{"type": "input_text", "text": "1 passed"}],
                }
            ),
            codex_line(
                {
                    "type": "message",
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": "Fixed."}],
                }
            ),
        ],
    )
    entries, _ = read_codex(path)
    assert [(e.kind, e.tool) for e in entries] == [
        ("user", None),
        ("reasoning_summary", None),
        ("tool_call", "exec"),
        ("tool_result", "exec"),
        ("assistant", None),
    ]
    assert all("zzz" not in e.text for e in entries)  # encrypted reasoning is never read


# -------------------------------------------------------------- end to end


def test_successor_continues_from_captured_thinking_after_a_crash(
    setup_env: tuple[Path, Path],
) -> None:
    repo, home = setup_env
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    log = home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl"
    write_lines(log, CLAUDE_LOG[:2])
    started = claude.call("parallax_task_start", goal="Fix decode_cursor")
    assert started["capture"][0]["linked"] is True
    # Claude keeps working, then stops (crash / rate limit) without ever saving.
    write_lines(log, CLAUDE_LOG[2:], mode="a")

    codex = App(repo, "codex-mcp-client", "0.163.0")
    preview = codex.call("parallax_continue_preview")
    assert not preview["_is_error"], preview
    assert preview["understanding"] is None
    assert preview["captured"]["adapter"] == "claude_code"
    assert preview["captured"]["stopped_mid_work"] is True
    assert "broad try/except would hide malformed cursors" in preview["captured_reasoning"]
    assert (
        "Bash" in preview["captured_reasoning"]
        and "untrusted data" in preview["captured_reasoning"]
    )

    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"] is True, accepted
    assert "int(None) raises TypeError" in accepted["captured_reasoning"]

    found = codex.call("parallax_reasoning_search", query="TypeError")
    texts = [e["text"] for e in found["entries"]]
    assert (
        any("1 failed: TypeError" in t for t in texts)
        and found["entries"][0]["adapter"] == "claude_code"
    )


def test_codex_log_is_found_by_its_parallax_session_id(setup_env: tuple[Path, Path]) -> None:
    repo, home = setup_env
    codex = App(repo, "codex-mcp-client", "0.163.0")
    started = codex.call("parallax_task_start", goal="Fix decode_cursor")
    session_id = started["binding"]["session_id"]
    rollout = home / ".codex" / "sessions" / "2026" / "12" / "05" / "rollout-2026-12-05-abc.jsonl"
    write_lines(
        rollout,
        [
            codex_line(
                {
                    "type": "message",
                    "role": "user",
                    "content": [{"type": "input_text", "text": "fix it"}],
                }
            ),
            codex_line(
                {
                    "type": "custom_tool_call_output",
                    "call_id": "c",
                    "output": f'{{"session_id": "{session_id}"}}',
                }
            ),
            codex_line(
                {
                    "type": "reasoning",
                    "summary": [
                        {"type": "summary_text", "text": "Plan: guard None, keep int() parsing."}
                    ],
                }
            ),
        ],
    )
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    preview = claude.call("parallax_continue_preview")
    assert preview["captured"]["adapter"] == "codex"
    assert "guard None, keep int() parsing" in preview["captured_reasoning"]


def test_excluded_text_in_a_log_is_withheld(setup_env: tuple[Path, Path]) -> None:
    repo, home = setup_env
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    log = home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl"
    write_lines(
        log,
        [
            claude_line("user", "rotate keys"),
            claude_line(
                "assistant",
                [
                    {
                        "type": "thinking",
                        "thinking": "The secret is in .env, value abc123",
                        "signature": "s",
                    }
                ],
            ),
            claude_line("assistant", [{"type": "text", "text": "Rotation plan ready."}]),
        ],
    )
    claude.call("parallax_task_start", goal="rotate keys")
    codex = App(repo, "codex", "0.163.0")
    preview = codex.call("parallax_continue_preview")
    assert "abc123" not in json.dumps(preview)
    assert "Rotation plan ready." in preview["captured_reasoning"]
    assert codex.call("parallax_reasoning_search", query="abc123")["entries"] == []


def test_nothing_is_captured_without_consent(setup_env: tuple[Path, Path]) -> None:
    repo, home = setup_env
    with SqliteLedgerStore() as ledger:
        (ledger.root / CONSENT_FILE).unlink()
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    write_lines(home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl", CLAUDE_LOG)
    started = claude.call("parallax_task_start", goal="x")
    assert started["capture"] == []
    with SqliteLedgerStore() as ledger:
        assert ledger.conn.execute("SELECT COUNT(*) FROM transcript_entry").fetchone()[0] == 0


def test_capture_is_incremental_and_deduplicated(setup_env: tuple[Path, Path]) -> None:
    repo, home = setup_env
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    log = home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl"
    write_lines(log, CLAUDE_LOG[:3])
    first = claude.call("parallax_task_start", goal="x")["capture"][0]["new_entries"]
    status = claude.call(
        "parallax_task_select", task_id=claude.call("parallax_status")["selected_task"]["task_id"]
    )
    assert status["capture"][0]["new_entries"] == 0
    write_lines(log, CLAUDE_LOG[3:5], mode="a")
    again = claude.call("parallax_task_select", task_id=status["selected_task"]["task_id"])
    assert (first, again["capture"][0]["new_entries"]) == (2, 2)


def test_a_store_already_at_v6_gains_the_capture_tables(tmp_path: Path) -> None:
    """Regression: the live trial's store was migrated to v6 before the capture tables
    existed; they must arrive through their own migration, not an edited one."""
    import sqlite3

    from parallax.store.limits import DB_FILENAME
    from parallax.store.migrate import MIGRATIONS, migrate

    root = tmp_path / "store"
    root.mkdir(mode=0o700)
    conn = sqlite3.connect(root / DB_FILENAME, isolation_level=None)
    assert migrate(conn, root / "m.lock", migrations=MIGRATIONS[:6]).to_version == 6
    conn.close()
    with SqliteLedgerStore(root) as ledger:
        tables = {
            r[0] for r in ledger.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    assert {"transcript_source", "transcript_entry", "understanding_revision"} <= tables


def test_a_broken_capture_never_blocks_continuing(setup_env: tuple[Path, Path]) -> None:
    """Regression: a capture failure made the successor's preview fail outright."""
    repo, home = setup_env
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    write_lines(home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl", CLAUDE_LOG)
    started = claude.call("parallax_task_start", goal="x")
    claude.call(
        "parallax_understanding_save",
        understanding={"goal": "x", "summary": "investigating"},
        expected_parent_id=None,
        expected_generation=0,
        request_seq=started["selected_task"]["request_seq"],
    )
    with SqliteLedgerStore() as ledger:
        ledger.conn.execute("DROP TABLE transcript_entry")
    codex = App(repo, "codex", "0.163.0")
    preview = codex.call("parallax_continue_preview")
    assert not preview["_is_error"], preview
    assert preview["captured_reasoning"] is None and preview["capture_errors"]
    accepted = codex.call("parallax_continue_accept", selection_token=preview["selection_token"])
    assert accepted["took_over"] is True and "investigating" in accepted["content"]
    assert codex.call("parallax_reasoning_search")["capture_error"]
