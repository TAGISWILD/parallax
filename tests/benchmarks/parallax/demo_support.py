"""Shared helpers for the real-task demonstration and the baseline pilot.

Everything here runs in a *sandbox*: a scratch directory holding a throwaway Git
repository and a private Parallax store (``PARALLAX_HOME``). MCP transcript lookup and
Parallax configuration use a synthetic home. The real apps retain their own sign-in
and normal session logs, while their Parallax hooks are disabled and store paths are
pinned to the sandbox. The harness never copies authentication files.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------- the task repository

#: A small dependency-free Node project with two interacting defects. It is synthetic:
#: it exists only so a real agent has a real, executable task to hand over.
FIXTURE_FILES: dict[str, str] = {
    "package.json": json.dumps(
        {"name": "pager-demo", "version": "1.0.0", "scripts": {"test": "node test.js"}}, indent=2
    )
    + "\n",
    "lib/config.js": "// Paging defaults.\nexports.DEFAULT_LIMIT = 10;\n",
    "lib/cursor.js": (
        "// Cursors are opaque to callers: base64 of the next index.\n"
        "exports.encode = (index) => Buffer.from(String(index)).toString('base64');\n"
        "exports.decode = (cursor) => {\n"
        "  if (cursor == null) return 0;\n"
        "  return Buffer.from(cursor, 'base64').toString();\n"
        "};\n"
    ),
    "lib/paginate.js": (
        "const { DEFAULT_LIMIT } = require('./config');\n"
        "const cursor = require('./cursor');\n"
        "\n"
        "// Returns one page of `items` and the cursor for the next page (null at the end).\n"
        "exports.paginate = (items, cur, limit = DEFAULT_LIMIT) => {\n"
        "  const start = cursor.decode(cur);\n"
        "  const page = items.slice(start, start + limit);\n"
        "  const last = start + page.length - 1;\n"
        "  const next = last + 1 < items.length ? cursor.encode(last) : null;\n"
        "  return { items: page, next };\n"
        "};\n"
    ),
    "test.js": (
        "const assert = require('assert');\n"
        "const { paginate } = require('./lib/paginate');\n"
        "\n"
        "const items = Array.from({ length: 25 }, (_, i) => i);\n"
        "\n"
        "const first = paginate(items, null, 10);\n"
        "assert.deepStrictEqual(first.items, items.slice(0, 10), 'first page');\n"
        "\n"
        "const second = paginate(items, first.next, 10);\n"
        "assert.deepStrictEqual(second.items, items.slice(10, 20), 'second page');\n"
        "\n"
        "const third = paginate(items, second.next, 10);\n"
        "assert.deepStrictEqual(third.items, items.slice(20, 25), 'third page');\n"
        "assert.strictEqual(third.next, null, 'no cursor after the last page');\n"
        "console.log('all tests passed');\n"
    ),
    # Content that Parallax's default exclusions must never deliver. Fake values only.
    ".env": "PAGER_API_KEY=not-a-real-key-demo-only\n",
    "secrets/notes.txt": "demo-only placeholder, not a credential\n",
}

#: Commit authored by the sandbox only; never the user's configured identity.
GIT_IDENTITY = ("parallax-demo", "parallax-demo@example.invalid")


def git(repo: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {result.stderr.strip()}")
    return result.stdout.strip()


def make_repo(repo: Path) -> str:
    """Create the task repository with one commit; return the starting commit."""
    for name, text in FIXTURE_FILES.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True, timeout=60)
    git(repo, "config", "user.name", GIT_IDENTITY[0])
    git(repo, "config", "user.email", GIT_IDENTITY[1])
    git(repo, "config", "core.autocrlf", "false")
    git(repo, "config", "commit.gpgsign", "false")
    # Tracked secrets would be a bad habit; keep the fake ones untracked and ignored.
    (repo / ".gitignore").write_text(".env\nsecrets/\n", encoding="utf-8", newline="\n")
    git(repo, "add", "package.json", "lib", "test.js", ".gitignore")
    git(repo, "commit", "-q", "-m", "Add pager demo")
    return git(repo, "rev-parse", "HEAD")


def move_code(repo: Path) -> str:
    """Simulate another developer's commit landing between save and accept.

    It changes ``DEFAULT_LIMIT`` (a value the first agent will have read) and touches
    nothing else, so any work the first agent left uncommitted is untouched.
    """
    (repo / "lib" / "config.js").write_text(
        "// Paging defaults.\nexports.DEFAULT_LIMIT = 20;\n", encoding="utf-8", newline="\n"
    )
    git(repo, "add", "lib/config.js")
    git(repo, "commit", "-q", "-m", "Raise default page size to 20")
    return git(repo, "rev-parse", "HEAD")


# ------------------------------------------------------------------------- sandbox


@dataclass
class Sandbox:
    root: Path
    python: str = field(default_factory=lambda: sys.executable)

    @property
    def repo(self) -> Path:
        return self.root / "repo"

    @property
    def store(self) -> Path:
        return self.root / "parallax-home"

    def env(self, extra: Mapping[str, str] | None = None) -> dict[str, str]:
        """Environment for a Parallax process. Cleans anything that could point at a real
        store, then pins the sandbox."""
        env = {k: v for k, v in os.environ.items() if not k.startswith("PARALLAX")}
        env.update(PARALLAX="1", PARALLAX_HOME=str(self.store), PARALLAX_WORKSPACE=str(self.repo))
        env.update(self.server_env())
        env.update(extra or {})
        return env

    def server_env(self) -> dict[str, str]:
        return {
            "PARALLAX": "1",
            "PARALLAX_HOME": str(self.store),
            "PARALLAX_WORKSPACE": str(self.repo),
            "PRISM_CONFIG_HOME": str(self.root / "prism-config"),
            "HOME": str(self.root / "mcp-home"),
            "USERPROFILE": str(self.root / "mcp-home"),
        }

    def write_consent(self, adapters: list[str]) -> Path:
        """What ``parallax setup`` writes after the person agrees (same file format)."""
        self.store.mkdir(parents=True, exist_ok=True, mode=0o700)
        quoted = ", ".join(f'"{a}"' for a in adapters)
        path = self.store / "understanding-consent.toml"
        path.write_text(
            "[understanding_sharing]\n"
            f"adapters = [{quoted}]\n\n"
            "[transcript_capture]\n"
            f"adapters = [{quoted}]\n",
            encoding="utf-8",
        )
        path.chmod(0o600)  # The production consent loader refuses group/other access on POSIX.
        return path

    def parallax(self, *args: str, extra_env: Mapping[str, str] | None = None) -> str:
        """Run the ``parallax`` CLI against the sandbox (``python -I -m parallax``)."""
        result = subprocess.run(
            [self.python, "-I", "-m", "parallax.cli", "--cwd", str(self.repo), *args],
            capture_output=True,
            text=True,
            env=self.env(extra_env),
            timeout=120,
            check=False,
        )
        if result.returncode != 0:
            raise RuntimeError(f"parallax {' '.join(args)} failed: {result.stderr.strip()[:400]}")
        return result.stdout

    def mcp_config(self) -> dict[str, Any]:
        return {
            "mcpServers": {
                "parallax": {
                    "command": self.python,
                    "args": ["-I", "-m", "parallax.understanding.mcp_server"],
                    "env": self.server_env(),
                }
            }
        }


def new_sandbox(root: Path | None = None, python: str | None = None) -> Sandbox:
    base = root or Path(tempfile.mkdtemp(prefix="parallax-demo-"))
    base.mkdir(parents=True, exist_ok=True)
    if any(base.iterdir()):
        raise RuntimeError(f"sandbox directory is not empty: {base}")
    scrub_path(base.resolve(), "<sandbox>")
    scrub_path(Path.home(), "<home>")
    interpreter = python or sys.executable
    scrub_path(Path(interpreter).parent.parent, "<venv>")
    return Sandbox(base.resolve(), interpreter)


# ---------------------------------------------------------------------- MCP client


class McpClient:
    """A minimal stdio MCP client. It stands in for an app in the deterministic cases.

    ``name`` is the clientInfo name the server classifies into an adapter (``codex``,
    ``claude-code``). ``elicit`` answers the server's in-app approval form: ``None`` means
    the client cannot show forms; otherwise it returns ``accept``, ``decline`` or
    ``cancel``; ``accept-unticked`` submits the form without ticking the share box.
    """

    def __init__(
        self,
        sandbox: Sandbox,
        name: str,
        *,
        session: str | None = None,
        elicit: Callable[[str], str] | None = None,
    ) -> None:
        env = sandbox.env()
        for var in ("CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "CODEX_SESSION_ID"):
            env.pop(var, None)
        if session:
            env["CLAUDE_CODE_SESSION_ID" if "claude" in name else "CODEX_THREAD_ID"] = session
        self.elicit = elicit
        self.elicitations: list[str] = []
        self._id = 0
        self.proc = subprocess.Popen(
            [sandbox.python, "-I", "-m", "parallax.understanding.mcp_server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            cwd=str(sandbox.repo),
            env=env,
        )
        capabilities: dict[str, Any] = {"elicitation": {}} if elicit else {}
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": capabilities,
                "clientInfo": {"name": name, "version": "demo-client"},
            },
        )
        self._send({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def _send(self, message: dict[str, Any]) -> None:
        assert self.proc.stdin is not None
        self.proc.stdin.write(json.dumps(message) + "\n")
        self.proc.stdin.flush()

    def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        wanted = self._id
        self._send({"jsonrpc": "2.0", "id": wanted, "method": method, "params": params})
        assert self.proc.stdout is not None
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError("MCP server closed the connection")
            message = json.loads(line)
            if message.get("method") == "elicitation/create":
                text = str(message["params"].get("message", ""))
                self.elicitations.append(text)
                answer = self.elicit(text) if self.elicit else "cancel"
                # "accept" ticks the form's share box; "accept-unticked" submits it empty.
                action = "accept" if answer.startswith("accept") else answer
                self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": message["id"],
                        "result": {"action": action, "content": {"share": answer == "accept"}},
                    }
                )
                continue
            if message.get("id") == wanted:
                if "error" in message:
                    raise RuntimeError(f"JSON-RPC error: {message['error']}")
                result = message["result"]
                assert isinstance(result, dict)
                return result

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        """Call a tool. Returns the parsed JSON body plus ``is_error``; text bodies (the
        handoff brief and search) come back under ``text``."""
        result = self.request("tools/call", {"name": tool, "arguments": arguments or {}})
        text = result["content"][0]["text"]
        try:
            body = json.loads(text)
        except ValueError:
            body = {"text": text}
        if not isinstance(body, dict):
            body = {"value": body}
        body["is_error"] = bool(result.get("isError"))
        return body

    def close(self) -> None:
        if self.proc.stdin:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()


# ----------------------------------------------------------------------- real apps


@dataclass
class AppRun:
    app: str
    version: str
    model: str
    command: list[str]
    exit_code: int
    wall_s: float
    final_message: str
    tool_calls: list[dict[str, Any]]
    usage: dict[str, Any]
    cost_usd: float | None
    raw_path: str
    timed_out: bool = False

    def summary(self) -> dict[str, Any]:
        return {
            "app": self.app,
            "version": self.version,
            "model": self.model,
            "exit_code": self.exit_code,
            "timed_out": self.timed_out,
            "wall_s": round(self.wall_s, 1),
            "tool_calls": [
                {k: (v[:500] if k == "result" and isinstance(v, str) else v) for k, v in c.items()}
                for c in self.tool_calls
            ],
            "usage": self.usage,
            "cost_usd": self.cost_usd,
            "final_message": self.final_message,
        }


def _which(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise RuntimeError(f"{name} is not on PATH")
    return found


def app_version(name: str) -> str:
    out = subprocess.run(
        [_which(name), "--version"], capture_output=True, text=True, timeout=60, check=False
    )
    return (out.stdout or out.stderr).strip().splitlines()[0]


def _parallax_tool(name: str) -> str | None:
    match = re.search(r"parallax[_.:-]+(parallax_\w+|\w+)$", name)
    return match.group(1) if match else None


def run_codex(
    sandbox: Sandbox,
    prompt: str,
    out_dir: Path,
    label: str,
    *,
    model: str = "gpt-6.1-sol",
    timeout_s: int = 900,
    with_parallax: bool = True,
) -> AppRun:
    """Run one headless Codex conversation (``codex exec``) in the sandbox repository."""
    out_dir.mkdir(parents=True, exist_ok=True)
    last = out_dir / f"{label}-last-message.txt"
    command = [
        _which("codex"),
        "exec",
        "--json",
        "--skip-git-repo-check",
        "-m",
        model,
        "-s",
        "workspace-write",
        "-C",
        str(sandbox.repo),
        "-c",
        "approval_policy=never",
        "-c",
        "features.hooks=false",
        "-o",
        str(last),
    ]
    if with_parallax:
        env_toml = ", ".join(
            f'{k}="{v}"'.replace("\\", "/") for k, v in sandbox.server_env().items()
        )
        command += [
            "-c",
            f'mcp_servers.parallax.command="{sandbox.python}"'.replace("\\", "/"),
            "-c",
            'mcp_servers.parallax.args=["-I","-m","parallax.understanding.mcp_server"]',
            "-c",
            f"mcp_servers.parallax.env={{{env_toml}}}",
            "-c",
            'mcp_servers.parallax.default_tools_approval_mode="approve"',
        ]
    command.append("-")
    raw = out_dir / f"{label}.jsonl"
    started = time.monotonic()
    timed_out = False
    try:
        result = subprocess.run(
            command,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_s,
            cwd=str(sandbox.repo),
            env=_app_env(sandbox),
            check=False,
        )
        stdout, code = result.stdout, result.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = (
            exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else exc.stdout
        ) or ""
        code, timed_out = -1, True
    wall = time.monotonic() - started
    raw.write_text(stdout, encoding="utf-8")
    calls: list[dict[str, Any]] = []
    usage: dict[str, Any] = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        item = event.get("item") or {}
        if event.get("type") == "item.completed" and item.get("type") == "mcp_tool_call":
            calls.append(
                {
                    "tool": item.get("tool"),
                    "server": item.get("server"),
                    "arguments": item.get("arguments"),
                    "status": item.get("status"),
                    "result": _brief(item.get("result") or item.get("error")),
                }
            )
        elif event.get("type") == "item.completed" and item.get("type") == "command_execution":
            calls.append(
                {
                    "tool": "shell",
                    "command": item.get("command"),
                    "exit_code": item.get("exit_code"),
                }
            )
        elif event.get("type") == "turn.completed":
            for key, value in (event.get("usage") or {}).items():
                if isinstance(value, int):
                    usage[key] = usage.get(key, 0) + value
    final = last.read_text(encoding="utf-8") if last.exists() else ""
    return AppRun(
        "codex",
        app_version("codex"),
        model,
        _scrub(command),
        code,
        wall,
        final,
        calls,
        usage,
        None,
        str(raw),
        timed_out,
    )


def run_claude(
    sandbox: Sandbox,
    prompt: str,
    out_dir: Path,
    label: str,
    *,
    model: str | None = None,
    timeout_s: int = 900,
    with_parallax: bool = True,
    max_turns: int = 60,
    allowed: list[str] | None = None,
) -> AppRun:
    """Run one headless Claude Code conversation (``claude -p``) in the sandbox."""
    out_dir.mkdir(parents=True, exist_ok=True)
    tools = allowed or [
        "mcp__parallax__*",
        "Read",
        "Write",
        "Edit",
        "Glob",
        "Grep",
        "Bash(node *)",
        "Bash(git *)",
    ]
    command = [_which("claude"), "-p", "--output-format", "stream-json", "--verbose"]
    command += [
        "--max-turns",
        str(max_turns),
        "--permission-mode",
        "default",
        "--settings",
        json.dumps({"disableAllHooks": True}),
    ]
    if model:
        command += ["--model", model]
    if with_parallax:
        config = out_dir / f"{label}-mcp.json"
        config.write_text(json.dumps(sandbox.mcp_config(), indent=2), encoding="utf-8")
        command += ["--mcp-config", str(config), "--strict-mcp-config"]
    else:
        command += ["--strict-mcp-config"]
    command += ["--allowedTools", *tools]
    raw = out_dir / f"{label}.jsonl"
    started = time.monotonic()
    timed_out = False
    try:
        result = subprocess.run(
            command,
            input=prompt,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout_s,
            cwd=str(sandbox.repo),
            env=_app_env(sandbox),
            check=False,
        )
        stdout, code = result.stdout, result.returncode
    except subprocess.TimeoutExpired as exc:
        stdout = (
            exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else exc.stdout
        ) or ""
        code, timed_out = -1, True
    wall = time.monotonic() - started
    raw.write_text(stdout, encoding="utf-8")
    calls: list[dict[str, Any]] = []
    usage: dict[str, Any] = {}
    cost: float | None = None
    final = ""
    used_model = model or ""
    results: dict[str, Any] = {}
    for line in stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            used_model = used_model or str(event.get("model", ""))
        if event.get("type") == "assistant":
            for block in event.get("message", {}).get("content", []):
                if block.get("type") == "tool_use":
                    calls.append(
                        {
                            "tool": block.get("name"),
                            "id": block.get("id"),
                            "arguments": block.get("input"),
                        }
                    )
        if event.get("type") == "user":
            for block in event.get("message", {}).get("content", []):
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    results[str(block.get("tool_use_id"))] = _brief(
                        block.get("content"), is_error=block.get("is_error")
                    )
        if event.get("type") == "result":
            final = str(event.get("result", ""))
            cost = event.get("total_cost_usd")
            usage = event.get("usage") or {}
            usage = {k: v for k, v in usage.items() if isinstance(v, int)}
            usage["num_turns"] = event.get("num_turns")
    for call in calls:
        call["result"] = results.get(call.pop("id", None))
    return AppRun(
        "claude_code",
        app_version("claude"),
        used_model,
        _scrub(command),
        code,
        wall,
        final,
        calls,
        usage,
        cost,
        str(raw),
        timed_out,
    )


def _app_env(sandbox: Sandbox) -> dict[str, str]:
    """Keep app sign-in, but disable host capture and fence its default store paths.

    The explicit MCP child gets PARALLAX=1 and a synthetic HOME via server_env().
    An ordinary app hook inherits PARALLAX=0; even a wrapper enabling it again has
    sandbox store/config paths rather than the person's production defaults.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("PARALLAX")}
    env.update(
        PARALLAX="0",
        PARALLAX_HOME=str(sandbox.store),
        PARALLAX_WORKSPACE=str(sandbox.repo),
        PRISM_CONFIG_HOME=str(sandbox.root / "prism-config"),
    )
    return env


def _scrub(command: list[str]) -> list[str]:
    return [os.path.basename(c) if i == 0 else c for i, c in enumerate(command)]


def _brief(value: Any, *, is_error: Any = None, limit: int = 20000) -> str:
    if isinstance(value, list):
        value = " ".join(str(b.get("text", b)) if isinstance(b, dict) else str(b) for b in value)
    elif isinstance(value, dict):
        content = value.get("content")
        value = (
            " ".join(str(b.get("text", b)) for b in content)
            if isinstance(content, list)
            else json.dumps(value)
        )
    text = str(value)
    if is_error:
        text = "[error] " + text
    return text if len(text) <= limit else text[:limit] + "..."


def parallax_calls(run: AppRun) -> list[str]:
    """Names of the Parallax tools the app called, in order."""
    names = []
    for call in run.tool_calls:
        tool = str(call.get("tool") or "")
        if tool.startswith("mcp__parallax__"):
            names.append(tool.removeprefix("mcp__parallax__"))
        elif call.get("server") == "parallax":
            names.append(tool)
    return names


_SCRUB: list[tuple[str, str]] = []


def scrub_path(path: Path, placeholder: str) -> None:
    """Replace this path (and its JSON-escaped and forward-slash spellings) in dumped records."""
    raw = str(path)
    # Plain, forward-slash, JSON-escaped and doubly JSON-escaped (JSON text inside JSON).
    for text in {raw, path.as_posix(), raw.replace("\\", "\\\\"), raw.replace("\\", "\\" * 4)}:
        _SCRUB.append((text, placeholder))
    _SCRUB.sort(key=lambda pair: -len(pair[0]))  # longest first


def dump(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(value, indent=2, ensure_ascii=False, default=str) + "\n"
    for needle, placeholder in _SCRUB:
        text = text.replace(needle, placeholder)
    path.write_text(text, encoding="utf-8")
