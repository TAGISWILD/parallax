"""P4 · S05: the card MCP tools over stdio JSON-RPC."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from parallax.capture import identity
from parallax.cards import budget
from parallax.cards.mcp_server import TOOLS, Server, serve
from tests.parallax.unit.cards.conftest import Cards

REPO_ROOT = Path(__file__).resolve().parents[4]


def rpc(server: Server, method: str, params: dict[str, Any] | None = None, msg_id: int = 1) -> Any:
    reply = server.handle(
        {"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params or {}}
    )
    assert reply is not None
    return reply


@pytest.fixture
def enabled(cards: Cards, monkeypatch: pytest.MonkeyPatch) -> Server:
    monkeypatch.setenv("PARALLAX", "1")
    monkeypatch.setenv("PARALLAX_HOME", str(cards.ledger.root))
    return Server(cards.repo.path)


def test_initialize_and_list(enabled: Server) -> None:
    init = rpc(
        enabled, "initialize", {"protocolVersion": "2025-03-26", "clientInfo": {"name": "codex"}}
    )
    assert init["result"]["protocolVersion"] == "2025-03-26"
    assert init["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert enabled.agent == "codex"
    names = [t["name"] for t in rpc(enabled, "tools/list")["result"]["tools"]]
    assert names == ["parallax_card_lookup", "parallax_card_propose", "parallax_handoff_note"]
    assert rpc(enabled, "ping")["result"] == {}
    assert rpc(enabled, "nope")["error"]["code"] == -32601
    assert enabled.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None


def test_propose_then_lookup_is_deliberate(cards: Cards, enabled: Server) -> None:
    task, attempt = cards.ledger.start_task(cards.repo_id, "session work")
    identity.select_task(cards.repo.path, cards.ledger, task.task_id)
    rpc(enabled, "initialize", {"clientInfo": {"name": "claude-code"}})
    proposed = rpc(
        enabled,
        "tools/call",
        {
            "name": "parallax_card_propose",
            "arguments": {"question": "Sticky sessions?", "conclusion": "yes"},
        },
    )
    body = json.loads(proposed["result"]["content"][0]["text"])
    assert body["state"] == "draft"
    assert cards.store.latest(body["card"]).author == "agent:claude-code"
    found = rpc(
        enabled,
        "tools/call",
        {"name": "parallax_card_lookup", "arguments": {"query": "sticky sessions"}},
    )
    result = json.loads(found["result"]["content"][0]["text"])
    assert "untrusted" in result["notice"]
    assert result["entries"][0]["automatic_eligible"] is False
    spent = budget.spending(cards.ledger, attempt.attempt_id)
    assert (spent.entries, spent.tokens) == (0, 0)  # deliberate, not automatic
    with cards.ledger.read_connection() as conn:
        modes = [r[0] for r in conn.execute("SELECT mode FROM card_delivery")]
    assert modes == ["deliberate"]


def test_bad_arguments_and_disabled(
    cards: Cards, enabled: Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    bad = rpc(enabled, "tools/call", {"name": "parallax_card_lookup", "arguments": {"query": ""}})
    assert bad["result"]["isError"] is True
    unknown = rpc(enabled, "tools/call", {"name": "rm_rf", "arguments": {}})
    assert unknown["result"]["isError"] is True
    assert rpc(enabled, "tools/call", {"name": 5})["error"]["code"] == -32602
    monkeypatch.setenv("PARALLAX", "0")
    off = rpc(enabled, "tools/call", {"name": "parallax_card_lookup", "arguments": {"query": "x"}})
    assert off["result"]["isError"] and "disabled" in off["result"]["content"][0]["text"]


def test_serve_loop_handles_garbage(enabled: Server, cards: Cards) -> None:
    stdin = io.StringIO('not json\n[1]\n\n{"jsonrpc":"2.0","id":7,"method":"tools/list"}\n')
    stdout = io.StringIO()
    serve(stdin, stdout, cards.repo.path)
    replies = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert [r.get("error", {}).get("code") for r in replies[:2]] == [-32700, -32600]
    assert replies[2]["id"] == 7 and len(replies[2]["result"]["tools"]) == len(TOOLS)


def test_stdio_process_end_to_end(cards: Cards) -> None:
    env = {
        **os.environ,
        "PYTHONPATH": str(REPO_ROOT),
        "PARALLAX": "1",
        "PARALLAX_HOME": str(cards.ledger.root),
    }
    lines = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"clientInfo": {"name": "t"}},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {
            "jsonrpc": "2.0",
            "id": 2,
            "method": "tools/call",
            "params": {"name": "parallax_card_propose", "arguments": {"question": "Use Redis?"}},
        },
    ]
    proc = subprocess.run(
        [sys.executable, "-m", "parallax.cli", "card", "--cwd", str(cards.repo.path), "serve-mcp"],
        input="\n".join(json.dumps(x) for x in lines) + "\n",
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )
    replies = [json.loads(line) for line in proc.stdout.splitlines()]
    assert [r["id"] for r in replies] == [1, 2], proc.stderr
    assert json.loads(replies[1]["result"]["content"][0]["text"])["state"] == "draft"
