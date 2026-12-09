"""Step 2: automatic capture of app session logs and continuing from captured thinking."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from parallax.capture import identity
from parallax.contracts.schema import load_schema
from parallax.installer import CONSENT_FILE
from parallax.store.migrate import split_statements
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
        any("int(None) raises TypeError" in t for t in texts)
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
    log.write_text("")
    claude.call("parallax_task_start", goal="rotate keys")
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
    assert (first, again["capture"][0]["new_entries"]) == (0, 2)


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


def test_pre_task_log_text_never_enters_storage_or_delivery(setup_env: tuple[Path, Path]) -> None:
    repo, home = setup_env
    log = home / ".claude/projects/-repo" / f"{CLAUDE_SESSION}.jsonl"
    write_lines(log, [claude_line("user", "pre_task_unrelated_private_message")])
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    claude.call("parallax_task_start", goal="unrelated new task")
    write_lines(
        log,
        [claude_line("assistant", [{"type": "text", "text": "task_specific_progress"}])],
        mode="a",
    )
    codex = App(repo, "codex", "0.163.0")
    preview = codex.call("parallax_continue_preview")
    assert "task_specific_progress" in json.dumps(preview)
    assert "pre_task_unrelated_private_message" not in json.dumps(preview)
    assert (
        codex.call("parallax_reasoning_search", query="pre_task_unrelated_private_message")[
            "entries"
        ]
        == []
    )
    with SqliteLedgerStore() as ledger:
        assert not ledger.conn.execute(
            "SELECT 1 FROM transcript_entry WHERE text LIKE '%pre_task_unrelated_private_message%'"
        ).fetchall()
        assert ledger.conn.execute("SELECT start_line FROM transcript_source").fetchone()[0] == 1


def test_source_exclusions_survive_a_destination_worktree(setup_env: tuple[Path, Path]) -> None:
    repo, home = setup_env
    source = GitRepo(repo)
    other = repo.parent / "destination"
    source.git("worktree", "add", "-b", "destination", str(other))
    with SqliteLedgerStore() as ledger:
        identity.register(other, ledger)
    (repo / "pyproject.toml").write_text('[tool.prism]\nparallax_exclude = ["private/**"]\n')
    log = home / ".claude/projects/-repo" / f"{CLAUDE_SESSION}.jsonl"
    log.write_text("")
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    started = claude.call("parallax_task_start", goal="source policy test")
    write_lines(
        log,
        [
            claude_line(
                "assistant", [{"type": "text", "text": "private/fixture.txt source_only_secret"}]
            ),
            claude_line("assistant", [{"type": "text", "text": "public progress"}]),
        ],
        mode="a",
    )
    codex = App(other, "codex", "0.163.0")
    codex.call("parallax_task_select", task_id=started["task_id"])
    preview = codex.call("parallax_continue_preview")
    assert "public progress" in json.dumps(preview)
    assert "source_only_secret" not in json.dumps(preview)
    assert codex.call("parallax_reasoning_search", query="source_only_secret")["entries"] == []
    with SqliteLedgerStore() as ledger:
        assert not ledger.conn.execute(
            "SELECT 1 FROM transcript_entry WHERE text LIKE '%source_only_secret%'"
        ).fetchall()
        assert (
            ledger.conn.execute(
                "SELECT COUNT(*) FROM transcript_entry WHERE withheld=1"
            ).fetchone()[0]
            >= 1
        )


@pytest.mark.parametrize("policy_location", ["source", "destination", "missing_source"])
def test_capture_delivery_rechecks_both_worktree_policies(
    setup_env: tuple[Path, Path], policy_location: str
) -> None:
    repo, home = setup_env
    other = repo.parent / "other"
    GitRepo(repo).git("worktree", "add", "-b", "other", str(other))
    with SqliteLedgerStore() as ledger:
        identity.register(other, ledger)
    log = home / ".claude/projects/-repo" / f"{CLAUDE_SESSION}.jsonl"
    log.write_text("")
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    started = claude.call("parallax_task_start", goal="recheck policies")
    write_lines(
        log,
        [
            claude_line(
                "assistant",
                [{"type": "text", "text": "later/fixture.txt already_stored_private_text"}],
            )
        ],
        mode="a",
    )
    claude.call("parallax_task_select", task_id=started["task_id"])
    with SqliteLedgerStore() as ledger:
        assert (
            ledger.conn.execute(
                "SELECT COUNT(*) FROM transcript_entry WHERE text LIKE '%already_stored_private_text%'"
            ).fetchone()[0]
            == 1
        )
        if policy_location == "missing_source":
            ledger.conn.execute(
                "UPDATE worktree SET last_seen_path=? WHERE last_seen_path=?",
                (str(repo / "missing"), str(repo)),
            )
    if policy_location != "missing_source":
        root = repo if policy_location == "source" else other
        (root / "pyproject.toml").write_text('[tool.prism]\nparallax_exclude=["later/**"]\n')
    codex = App(other, "codex", "0.163.0")
    codex.call("parallax_task_select", task_id=started["task_id"])
    assert "already_stored_private_text" not in json.dumps(codex.call("parallax_continue_preview"))
    assert (
        codex.call("parallax_reasoning_search", query="already_stored_private_text")["entries"]
        == []
    )


def _recreate_v8_schema(ledger: SqliteLedgerStore) -> None:
    """Recreate the pre-integrity, pre-sync schema in the seeded test database."""
    with ledger.write_transaction() as conn:
        for table in ("sync_intent", "outbox", "projection_cache", "sync_state"):
            conn.execute(f"DROP TABLE {table}")
        for column in ("file_identity", "prefix_bytes", "prefix_sha256"):
            conn.execute(f"ALTER TABLE transcript_source DROP COLUMN {column}")
        # A v8 store has the v6 notes table: the v15 anchor columns do not exist yet.
        conn.execute("DROP TABLE working_note")
        for statement in split_statements(load_schema("006_working_notes.sql")):
            conn.execute(statement)
        conn.execute("UPDATE schema_meta SET value='8' WHERE key='contract_version'")


@pytest.mark.parametrize(
    "mutation", ["replacement", "rewrite", "same_prefix_replacement", "consumed_rewrite", "legacy"]
)
def test_changed_transcript_boundary_never_imports_or_delivers_unrelated_text(
    setup_env: tuple[Path, Path], mutation: str
) -> None:
    repo, home = setup_env
    log = home / ".claude/projects/-repo" / f"{CLAUDE_SESSION}.jsonl"
    original = claude_line("user", "pre-task private text")
    write_lines(log, [original])
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    started = claude.call("parallax_task_start", goal="verify source integrity")
    if mutation == "consumed_rewrite":
        write_lines(log, [claude_line("user", "legitimate post-task text")], mode="a")
        claude.call("parallax_task_select", task_id=started["task_id"])
        with SqliteLedgerStore() as ledger:
            assert ledger.conn.execute("SELECT next_line FROM transcript_source").fetchone()[0] == 2
    if mutation == "legacy":
        with SqliteLedgerStore() as ledger:
            _recreate_v8_schema(ledger)
        write_lines(log, [claude_line("user", "unrelated_replacement_secret")], mode="a")
    else:
        lines = [
            original
            if mutation in ("same_prefix_replacement", "consumed_rewrite")
            else claude_line("user", "different history")
        ]
        lines += [claude_line("user", "unrelated_replacement_secret")] * 3
        if mutation in ("replacement", "same_prefix_replacement"):
            other = log.with_suffix(".replacement")
            write_lines(other, lines)
            other.replace(log)
        else:
            write_lines(log, lines)
    codex = App(repo, "codex", "0.163.0")
    preview = codex.call("parallax_continue_preview")
    assert "unrelated_replacement_secret" not in json.dumps(preview)
    assert "unrelated_replacement_secret" not in json.dumps(codex.call("parallax_reasoning_search"))
    with SqliteLedgerStore() as ledger:
        assert not ledger.conn.execute(
            "SELECT 1 FROM transcript_entry WHERE text LIKE '%unrelated_replacement_secret%'"
        ).fetchall()


def test_v8_imported_rows_are_preserved_but_not_delivered_after_upgrade(
    setup_env: tuple[Path, Path],
) -> None:
    repo, home = setup_env
    log = home / ".claude/projects/-repo" / f"{CLAUDE_SESSION}.jsonl"
    write_lines(log, [claude_line("user", "earlier conversation")])
    claude = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    started = claude.call("parallax_task_start", goal="legacy upgrade isolation")
    write_lines(log, [claude_line("user", "legitimate progress")], mode="a")
    claude.call("parallax_task_select", task_id=started["task_id"])
    secret = "unrelated_text_imported_by_v8"
    with SqliteLedgerStore() as ledger:
        _recreate_v8_schema(ledger)
        ledger.conn.execute(
            "INSERT INTO transcript_entry "
            "(session_id,line,part,at,kind,tool,text,truncated,withheld,captured_at) "
            "SELECT session_id,2,0,'2026-12-05T10:00:01.000Z','user',NULL,?,0,0,'now' "
            "FROM transcript_source",
            (secret,),
        )
    codex = App(repo, "codex", "0.163.0")
    preview = codex.call("parallax_continue_preview")
    assert not preview["_is_error"], preview
    assert preview["captured_reasoning"] is None
    assert secret not in json.dumps(preview)
    assert codex.call("parallax_reasoning_search", query=secret)["entries"] == []
    assert secret not in json.dumps(codex.call("parallax_reasoning_search"))
    with SqliteLedgerStore() as ledger:
        # Preserve originals for explicit recovery, without allowing normal reads.
        assert (
            ledger.conn.execute(
                "SELECT text FROM transcript_entry WHERE text=?", (secret,)
            ).fetchone()[0]
            == secret
        )
        assert (
            ledger.conn.execute("SELECT file_identity FROM transcript_source").fetchone()[0] is None
        )


@pytest.mark.parametrize("adapter", ["claude", "codex"])
@pytest.mark.parametrize("split", [False, True])
@pytest.mark.parametrize("excluded", [False, True])
def test_raw_tool_payloads_never_enter_storage_or_delivery(
    setup_env: tuple[Path, Path], adapter: str, split: bool, excluded: bool
) -> None:
    repo, home = setup_env
    secret = "synthetic_secret_never_store"
    command = "cat " + (".env" if excluded else "public.txt") + "; echo " + secret
    if adapter == "claude":
        log = home / ".claude/projects/-repo" / f"{CLAUDE_SESSION}.jsonl"
        write_lines(log, [claude_line("user", "earlier conversation")])
        source = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
        source.call("parallax_task_start", goal="test tool privacy")
        successor = App(repo, "codex", "0.163.0")
        call = claude_line(
            "assistant",
            [
                {
                    "type": "tool_use",
                    "id": "secret-call",
                    "name": "Bash",
                    "input": {"command": command},
                }
            ],
        )
        result = claude_line(
            "user", [{"type": "tool_result", "tool_use_id": "secret-call", "content": secret}]
        )
    else:
        source = App(repo, "codex", "0.163.0")
        started = source.call("parallax_task_start", goal="test tool privacy")
        log = home / ".codex/sessions/2026/12/05/rollout-privacy.jsonl"
        write_lines(
            log,
            [
                codex_line(
                    {
                        "type": "function_call_output",
                        "call_id": "start",
                        "output": started["binding"]["session_id"],
                    }
                )
            ],
        )
        successor = App(repo, "claude-code", "2.1.330")
        call = codex_line(
            {
                "type": "function_call",
                "name": "exec_command",
                "call_id": "secret-call",
                "arguments": command,
            }
        )
        result = codex_line(
            {"type": "function_call_output", "call_id": "secret-call", "output": secret}
        )
    write_lines(log, [call], mode="a")
    if split:
        successor.call("parallax_continue_preview")
    write_lines(log, [result], mode="a")
    preview = successor.call("parallax_continue_preview")
    search = successor.call("parallax_reasoning_search", query=secret)
    assert secret not in json.dumps(preview)
    assert search["entries"] == []
    with SqliteLedgerStore() as ledger:
        assert not ledger.conn.execute(
            "SELECT 1 FROM transcript_entry WHERE text LIKE ?", ("%" + secret + "%",)
        ).fetchall()


def test_legacy_tool_payloads_are_not_returned(setup_env: tuple[Path, Path]) -> None:
    from parallax.understanding.capture import TOOL_ACTIVITY

    repo, home = setup_env
    log = home / ".claude/projects/-repo" / f"{CLAUDE_SESSION}.jsonl"
    log.write_text("")
    source = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    source.call("parallax_task_start", goal="legacy tool privacy")
    with SqliteLedgerStore() as ledger:
        for line, kind in enumerate(("tool_call", "tool_result"), 10):
            ledger.conn.execute(
                "INSERT INTO transcript_entry SELECT session_id,?,0,'now',?,'Bash','legacy_secret_payload',0,0,'now' FROM transcript_source",
                (line, kind),
            )
    successor = App(repo, "codex", "0.163.0")
    entries = successor.call("parallax_reasoning_search")["entries"]
    assert all(e["text"] == TOOL_ACTIVITY for e in entries)
    assert not any(e["kind"] == "tool_result" for e in entries)
    assert not successor.call("parallax_reasoning_search", query="legacy_secret_payload")["entries"]


@pytest.mark.parametrize("revoke", ["remove", "empty", "malformed"])
def test_revoking_source_capture_consent_blocks_existing_text(
    setup_env: tuple[Path, Path], revoke: str
) -> None:
    repo, home = setup_env
    source = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    log = home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl"
    write_lines(log, [claude_line("user", "start")])
    source.call("parallax_task_start", goal="g")
    write_lines(
        log,
        [
            claude_line(
                "assistant",
                [{"type": "text", "text": "PRIVATE_PLAN_TEXT"}],
                at="2026-12-05T10:00:05Z",
            )
        ],
        "a",
    )
    successor = App(repo, "codex-mcp-client", "0.163.0")
    assert successor.call("parallax_reasoning_search", query="PRIVATE_PLAN")["entries"]
    with SqliteLedgerStore() as ledger:
        path = ledger.root / CONSENT_FILE
    if revoke == "remove":
        path.unlink()
    else:
        path.write_text(
            "["
            if revoke == "malformed"
            else (
                '[understanding_sharing]\nadapters = ["claude_code", "codex"]\n'
                "[transcript_capture]\nadapters = []\n"
            )
        )
    assert not successor.call("parallax_reasoning_search", query="PRIVATE_PLAN").get("entries")
    assert "PRIVATE_PLAN_TEXT" not in json.dumps(successor.call("parallax_continue_preview"))


@pytest.mark.parametrize("scope", ["session", "task", "all"])
def test_forget_removes_transcripts_and_source_links_only(
    setup_env: tuple[Path, Path], scope: str
) -> None:
    from typer.testing import CliRunner

    from parallax.cli import app

    repo, home = setup_env
    source = App(repo, "claude-code", "2.1.330", {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION})
    log = home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl"
    write_lines(log, [claude_line("user", "start")])
    started = source.call("parallax_task_start", goal="g")
    write_lines(
        log, [claude_line("assistant", [{"type": "text", "text": "PRIVATE_PLAN_TEXT"}])], "a"
    )
    successor = App(repo, "codex-mcp-client", "0.163.0")
    assert successor.call("parallax_reasoning_search", query="PRIVATE_PLAN")["entries"]
    with SqliteLedgerStore() as ledger:
        sid = ledger.find_session("claude_code", CLAUDE_SESSION)
        assert sid is not None
        task_id = sid.task_id
        session_id = sid.session_id
    args = ["--cwd", str(repo), "understanding", "forget", "--" + scope]
    if scope != "all":
        args.append(session_id if scope == "session" else task_id)
    refused = CliRunner().invoke(app, args)
    assert refused.exit_code != 0
    result = CliRunner().invoke(app, [*args, "--yes"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["deleted_entries"] > 0
    with SqliteLedgerStore() as ledger, ledger.read_connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM transcript_entry").fetchone()[0] == 0
        assert (
            conn.execute("SELECT COUNT(*) FROM transcript_source WHERE path != ''").fetchone()[0]
            == 0
        )
        assert ledger.session(session_id).task_id == task_id
        assert ledger.checkpoints(session_id)
    assert "PRIVATE_PLAN_TEXT" in log.read_text()
    assert started["task_id"] == task_id


def test_codex_forget_cannot_reimport_from_session_marker(setup_env: tuple[Path, Path]) -> None:
    from parallax.transcripts import home_dir
    from parallax.understanding.capture import TranscriptCapture

    repo, home = setup_env
    codex = App(repo, "codex-mcp-client", "0.163.0", {"CODEX_THREAD_ID": "codex-thread"})
    codex.call("parallax_task_start", goal="g")
    with SqliteLedgerStore() as ledger:
        session = ledger.find_session("codex", "codex-thread")
        assert session is not None
        log = home / ".codex" / "sessions" / "2026" / "12" / "05" / "rollout-forget.jsonl"
        write_lines(
            log,
            [
                codex_line(
                    {
                        "type": "message",
                        "role": "user",
                        "content": [{"type": "input_text", "text": session.session_id}],
                    }
                ),
                codex_line(
                    {
                        "type": "message",
                        "role": "assistant",
                        "content": [{"type": "output_text", "text": "FORGET_CODEX_TEXT"}],
                    }
                ),
            ],
        )
        capture = TranscriptCapture(ledger, home_dir())
        assert capture.sync(session).added > 0
        assert capture.entries([session.session_id], query="FORGET_CODEX_TEXT")
        assert capture.purge(session.session_id) > 0
        assert capture.sync(session).added == 0
        assert capture.source(session.session_id) is None
        assert not capture.entries([session.session_id])
        with ledger.read_connection() as conn:
            assert (
                conn.execute(
                    "SELECT path FROM transcript_source WHERE session_id=?", (session.session_id,)
                ).fetchone()[0]
                == ""
            )


@pytest.mark.parametrize("adapter", ["claude_code", "codex"])
def test_forget_fences_an_inflight_capture(
    setup_env: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch, adapter: str
) -> None:
    from parallax.transcripts import READERS, home_dir
    from parallax.understanding.capture import TranscriptCapture

    repo, home = setup_env
    app = App(
        repo,
        "claude-code" if adapter == "claude_code" else "codex-mcp-client",
        "1",
        {"CLAUDE_CODE_SESSION_ID": CLAUDE_SESSION, "CODEX_THREAD_ID": "codex-race"},
    )
    app.call("parallax_task_start", goal="g")
    with SqliteLedgerStore() as ledger:
        session = ledger.find_session(
            adapter, CLAUDE_SESSION if adapter == "claude_code" else "codex-race"
        )
        assert session is not None
        capture = TranscriptCapture(ledger, home_dir())
        if adapter == "claude_code":
            log = home / ".claude" / "projects" / "-repo" / f"{CLAUDE_SESSION}.jsonl"
            write_lines(log, [claude_line("user", "start")])
            capture.sync(session)
            write_lines(
                log, [claude_line("assistant", [{"type": "text", "text": "INFLIGHT_PRIVATE"}])], "a"
            )
        else:
            log = home / ".codex" / "sessions" / "2026" / "12" / "05" / "rollout-race.jsonl"
            write_lines(
                log,
                [
                    codex_line(
                        {
                            "type": "message",
                            "role": "user",
                            "content": [{"type": "input_text", "text": session.session_id}],
                        }
                    ),
                    codex_line(
                        {
                            "type": "message",
                            "role": "assistant",
                            "content": [{"type": "output_text", "text": "INFLIGHT_PRIVATE"}],
                        }
                    ),
                ],
            )
        original = READERS[adapter]

        def forget_during_parse(data: bytes, start: int = 0) -> Any:
            parsed = original(data, start)
            capture.purge(session.session_id)
            return parsed

        monkeypatch.setitem(READERS, adapter, forget_during_parse)
        with pytest.raises(ValueError, match="changed concurrently"):
            capture.sync(session)
        assert not capture.entries([session.session_id])
        assert capture.sync(session).added == 0
        with ledger.read_connection() as conn:
            assert (
                conn.execute(
                    "SELECT COUNT(*) FROM transcript_entry WHERE session_id=?",
                    (session.session_id,),
                ).fetchone()[0]
                == 0
            )
