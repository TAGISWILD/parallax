"""Abrupt-stop demo for handoff evidence, in a disposable repository and store.

    python scripts/handoff_evidence_demo.py

The outgoing agent is simulated by feeding Claude Code hook payloads to Parallax's
own capture; the test it "ran" is really run, and its real result is what gets
recorded. The successor talks to the real stdio MCP server. Nothing outside a
temporary directory is read or written, and no model is called.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

BROKEN = 'def after_login(next_url):\n    return "/"\n'
TEST = (
    "import unittest\n\nfrom redirect import after_login\n\n\n"
    "class RedirectTest(unittest.TestCase):\n"
    "    def test_keeps_next(self):\n"
    '        self.assertEqual(after_login("/orders"), "/orders")\n'
)
COMMAND = "python -m unittest test_redirect.py"


def run(repo: Path, *command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, cwd=repo, capture_output=True, text=True)


class Successor:
    """A fresh app session speaking to ``parallax.understanding.mcp_server``."""

    def __init__(self, repo: Path, thread: str) -> None:
        env = {**os.environ, "PYTHONPATH": str(ROOT), "CODEX_THREAD_ID": thread}
        self.process = subprocess.Popen(
            [sys.executable, "-m", "parallax.understanding.mcp_server"],
            cwd=repo,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.next_id = 0
        self.request(
            "initialize",
            {"clientInfo": {"name": "codex-mcp-client", "version": "demo"}, "capabilities": {}},
        )

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert self.process.stdin is not None and self.process.stdout is not None
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()
        reply: dict[str, Any] = json.loads(self.process.stdout.readline())
        return dict(reply["result"])

    def call(self, tool: str, **arguments: Any) -> dict[str, Any]:
        result = self.request("tools/call", {"name": tool, "arguments": arguments})
        body: dict[str, Any] = json.loads(result["content"][0]["text"])
        if result.get("isError"):
            raise RuntimeError(f"{tool}: {body}")
        return body

    def close(self) -> None:
        assert self.process.stdin is not None
        self.process.stdin.close()
        self.process.wait(timeout=30)


def show(title: str, response: dict[str, Any]) -> None:
    print(f"\n--- {title}: status={response['status']} labels={response.get('labels')}")
    for item in response["evidence"]:
        print(f"  [{item['type']}] {item['text']}\n      by {item['by']} | {item['ref']}")
    for line in response.get("limitations", []):
        print(f"  limitation: {line}")


def scenario(base: Path, name: str, *, understanding: bool) -> None:
    from parallax.capture import identity
    from parallax.capture.ingest import ingest_hook
    from parallax.handoff.delivery import Destination
    from parallax.store.sqlite import SqliteLedgerStore
    from parallax.understanding.retrieval import EVIDENCE_FIELDS
    from parallax.understanding.service import Host, UnderstandingService, grant_approval

    repo = base / name
    repo.mkdir()
    (repo / "redirect.py").write_text(BROKEN, encoding="utf-8")
    (repo / "test_redirect.py").write_text(TEST, encoding="utf-8")
    run(repo, "git", "init", "-q")
    run(repo, "git", "add", "-A")
    run(repo, "git", "-c", "user.name=demo", "-c", "user.email=demo@invalid", "commit", "-qm", "x")
    with SqliteLedgerStore() as ledger:
        reg = identity.register(repo, ledger)
        task, _ = ledger.start_task(reg.repo.repo_id, "Keep the next URL after login")
        identity.select_task(repo, ledger, task.task_id)

    def hook(event: str, **extra: Any) -> None:
        payload = {"session_id": f"outgoing-{name}", "cwd": str(repo), "hook_event_name": event}
        result = ingest_hook(
            event,
            {**payload, **extra},
            adapter_name="claude_code",
            background=False,
            scan_budget_ms=10_000,
        )
        assert result.status == "captured", result

    print(f"\n=== {name}: the outgoing agent edits, runs the test, then stops")
    hook("SessionStart")
    (repo / "redirect.py").write_text(BROKEN + "# tried here\n", encoding="utf-8")
    hook("PostToolUse", tool_name="Edit", tool_input={"file_path": str(repo / "redirect.py")})
    outcome = run(repo, sys.executable, "-B", "-m", "unittest", "test_redirect.py")
    print(f"the test really exited {outcome.returncode}")
    hook(
        "PostToolUseFailure" if outcome.returncode else "PostToolUse",
        tool_name="Bash",
        tool_input={"command": COMMAND},
    )
    if understanding:
        with SqliteLedgerStore() as ledger:
            host = Host("claude_code", "2.1.247", "anthropic", f"outgoing-{name}", "host_env")
            UnderstandingService(repo, ledger, host).save(
                {
                    "goal": "Keep the next URL after login",
                    "summary": "after_login ignores its argument",
                    "rejected": [
                        {"text": "redirect from the template", "reason": "API logins skip it"}
                    ],
                    "next_verification": "run test_redirect.py, then try an off-site next URL",
                },
                expected_parent_id=None,
                expected_generation=0,
                request_seq=1,
            )

    # What `parallax understanding approve --evidence` does for the successor app.
    with SqliteLedgerStore() as ledger:
        grant_approval(
            ledger.root.resolve(),
            Destination("codex", "openai", "mcp", "demo"),
            EVIDENCE_FIELDS,
        )

    successor = Successor(repo, f"successor-{name}")
    try:
        preview = successor.call("parallax_continue_preview")
        accepted = successor.call(
            "parallax_continue_accept", selection_token=preview["selection_token"]
        )
        handoff = {"workspace": str(repo), "handoff_id": accepted["handoff_id"]}
        brief = successor.call("parallax_handoff_brief", **handoff)
        show("brief", brief)
        found = successor.call("parallax_handoff_search", query="test_redirect.py", **handoff)
        show("search test_redirect.py", found)
    finally:
        successor.close()

    check = run(repo, sys.executable, "-B", "-m", "unittest", "test_redirect.py")
    print(f"\nsuccessor's own check: {COMMAND} exited {check.returncode}")
    print(check.stderr.strip().splitlines()[-1])
    assert brief["evidence"][0]["outcome"] == "failed" and check.returncode == outcome.returncode


def main() -> int:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as directory:
        base = Path(directory).resolve()
        os.environ.update(
            PARALLAX="1",
            PARALLAX_HOME=str(base / "store"),
            PRISM_CONFIG_HOME=str(base / "config"),
            PARALLAX_CLAUDE_CODE_VERSION="2.1.247",
        )
        scenario(base, "no-summary", understanding=False)
        scenario(base, "saved-understanding", understanding=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
