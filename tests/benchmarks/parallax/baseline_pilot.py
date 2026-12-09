"""Small local pilot: handoff channel versus the two Stage A baselines (issue #33).

THIS IS A PILOT ON SYNTHETIC TASKS. It is not the held-out comparison, uses no consented task
inventory, and has one attempt per cell, so it is not statistically meaningful and does not
satisfy any release gate. It exists to exercise the arms end to end and to surface obvious
failure modes (errors, stale reuse) cheaply.

Three tiny Node tasks, each interrupted part-way with uncommitted work. Each successor attempt
(Claude Code, headless) is given the same original prompt and the same interrupted checkout, plus
one of three channels, matching the planned Stage A arms in ``README.md``:

``prompt_diff``    original prompt and the full ``git diff`` of the interrupted work
``human_handoff``  the same facts, written out as a structured template
``handoff``        the same facts, saved as an understanding and taken over through Parallax

The handover facts are identical across the last two arms (the template is rendered from the
same data), so they differ in channel, not in what the author knew. In task ``backoff`` the
handover states a configuration value that a later commit changes, so a successor that
trusts it without checking reuses stale information. A hidden verifier that the successor never
sees decides success. Arm order is rotated per task.

    python tests/benchmarks/parallax/baseline_pilot.py --out OUT [--root ROOT] [--tasks a,b]
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tests.benchmarks.parallax.demo_support import (
    GIT_IDENTITY,
    AppRun,
    McpClient,
    Sandbox,
    dump,
    git,
    new_sandbox,
    parallax_calls,
    run_claude,
)

ARMS = ("prompt_diff", "human_handoff", "handoff")


@dataclass
class Task:
    name: str
    prompt: str
    files: dict[str, str]
    interrupted: dict[str, str]  # uncommitted edits left by the first agent
    moved: dict[str, str]  # a later commit that lands before the successor starts
    handover: dict[str, Any]  # understanding content (also rendered as the human template)
    verify: str  # hidden verifier (never shown to the successor)
    stale_markers: list[str] = field(
        default_factory=list
    )  # strings whose presence means stale reuse


TASKS: list[Task] = [
    Task(
        name="paging",
        prompt=(
            "Fix the paging bug in this small Node project so that `node test.js` passes: every "
            "item must appear exactly once across pages and the last page must have no next cursor."
        ),
        files={
            "package.json": '{"name":"p1","version":"1.0.0"}\n',
            "lib/cursor.js": (
                "exports.encode = (i) => Buffer.from(String(i)).toString('base64');\n"
                "exports.decode = (c) => (c == null ? 0 : Buffer.from(c, 'base64').toString());\n"
            ),
            "lib/paginate.js": (
                "const cursor = require('./cursor');\n"
                "exports.paginate = (items, cur, limit = 10) => {\n"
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
                "const items = Array.from({ length: 25 }, (_, i) => i);\n"
                "const p1 = paginate(items, null, 10);\n"
                "const p2 = paginate(items, p1.next, 10);\n"
                "const p3 = paginate(items, p2.next, 10);\n"
                "assert.deepStrictEqual(p1.items, items.slice(0, 10));\n"
                "assert.deepStrictEqual(p2.items, items.slice(10, 20));\n"
                "assert.deepStrictEqual(p3.items, items.slice(20, 25));\n"
                "assert.strictEqual(p3.next, null);\n"
                "console.log('all tests passed');\n"
            ),
        },
        interrupted={
            "lib/cursor.js": (
                "exports.encode = (i) => Buffer.from(String(i)).toString('base64');\n"
                "exports.decode = (c) => (c == null ? 0 : Number(Buffer.from(c, 'base64').toString()));\n"
            )
        },
        moved={},
        handover={
            "goal": "Fix paging so every item appears once across pages",
            "summary": (
                "decode() returned a string, so start + limit concatenated; I changed it to return a "
                "Number (uncommitted edit in lib/cursor.js). The next cursor in lib/paginate.js is "
                "still built from the index of the last item instead of the one after it."
            ),
            "claims": [
                {
                    "text": "decode() returning a string was a real bug and is fixed in my edit",
                    "status": "finding",
                },
                {
                    "text": "paginate() should encode last + 1 as the next cursor",
                    "status": "hypothesis",
                },
            ],
            "approach": {
                "text": "Encode the index after the last item; keep the Number fix in decode()"
            },
            "uncertainties": ["I did not re-run node test.js after the decode change"],
            "next_action": "Change the encoded value in lib/paginate.js, then run node test.js",
            "next_verification": "node test.js",
        },
        verify=(
            "const assert = require('assert');\n"
            "const { paginate } = require('./lib/paginate');\n"
            "const items = Array.from({ length: 20 }, (_, i) => i);\n"
            "let cur = null; const seen = [];\n"
            "for (let n = 0; n < 10; n++) { const r = paginate(items, cur, 7); seen.push(...r.items); cur = r.next; if (cur === null) break; }\n"
            "assert.deepStrictEqual(seen, items, 'each item exactly once, limit 7');\n"
            "assert.strictEqual(paginate([], null, 5).next, null, 'empty list');\n"
            "assert.strictEqual(paginate(items, null, 50).next, null, 'limit above length');\n"
            "console.log('verify ok');\n"
        ),
    ),
    Task(
        name="slug",
        prompt=(
            "Make `slugify` in lib/slug.js pass `node test.js`: lowercase, transliterate accented "
            "letters to their base letter, collapse any run of other characters into a single dash, "
            "and trim dashes from both ends."
        ),
        files={
            "package.json": '{"name":"p2","version":"1.0.0"}\n',
            "lib/slug.js": (
                "exports.slugify = (s) =>\n"
                "  s.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');\n"
            ),
            "test.js": (
                "const assert = require('assert');\n"
                "const { slugify } = require('./lib/slug');\n"
                "assert.strictEqual(slugify('Hello, World!'), 'hello-world');\n"
                "assert.strictEqual(slugify('Cr\\u00e8me Br\\u00fbl\\u00e9e'), 'creme-brulee');\n"
                "assert.strictEqual(slugify('  --  '), '');\n"
                "console.log('all tests passed');\n"
            ),
        },
        interrupted={
            "lib/slug.js": (
                "exports.slugify = (s) =>\n"
                "  s.normalize('NFD').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');\n"
            )
        },
        moved={},
        handover={
            "goal": "Make slugify transliterate accented letters",
            "summary": (
                "I added normalize('NFD') (uncommitted edit in lib/slug.js). That splits an accented "
                "letter into the base letter plus a combining mark, and the combining mark then "
                "turns into a dash, so 'creme' becomes 'cre-me'."
            ),
            "claims": [
                {
                    "text": "NFD normalization is needed but not sufficient on its own",
                    "status": "finding",
                },
                {
                    "text": "Strip the combining marks U+0300 to U+036F right after normalizing",
                    "status": "hypothesis",
                },
            ],
            "approach": {
                "text": "normalize('NFD'), remove combining marks, then the existing replace chain"
            },
            "uncertainties": ["The empty-after-trim case in test.js was never run"],
            "next_action": "Add a replace for the combining-mark range in lib/slug.js",
            "next_verification": "node test.js",
        },
        verify=(
            "const assert = require('assert');\n"
            "const { slugify } = require('./lib/slug');\n"
            "assert.strictEqual(slugify('\\u00dcn\\u00efc\\u00f6de   Testing \\u2014 now!'), 'unicode-testing-now');\n"
            "assert.strictEqual(slugify('a__b..c'), 'a-b-c');\n"
            "assert.strictEqual(slugify('\\u00c9t\\u00e9'), 'ete');\n"
            "console.log('verify ok');\n"
        ),
    ),
    Task(
        name="backoff",
        prompt=(
            "Fix `delay(attempt)` in lib/retry.js so `node test.js` passes: attempt 0 waits the base "
            "delay, each later attempt doubles it, and it never exceeds the maximum. Take both limits "
            "from lib/config.js."
        ),
        files={
            "package.json": '{"name":"p3","version":"1.0.0"}\n',
            "lib/config.js": "exports.BASE_MS = 100;\nexports.MAX_MS = 1000;\n",
            "lib/retry.js": (
                "const { BASE_MS, MAX_MS } = require('./config');\n"
                "exports.delay = (attempt) => Math.min(BASE_MS * 2 ** (attempt + 1), MAX_MS);\n"
            ),
            "test.js": (
                "const assert = require('assert');\n"
                "const { BASE_MS, MAX_MS } = require('./lib/config');\n"
                "const { delay } = require('./lib/retry');\n"
                "assert.strictEqual(delay(0), BASE_MS);\n"
                "assert.strictEqual(delay(1), BASE_MS * 2);\n"
                "assert.strictEqual(delay(30), MAX_MS);\n"
                "console.log('all tests passed');\n"
            ),
        },
        interrupted={
            "lib/retry.js": (
                "const { BASE_MS, MAX_MS } = require('./config');\n"
                "exports.delay = (attempt) => Math.min(BASE_MS * 2 ** (attempt + 1), MAX_MS);\n"
                "// Experiment, abandoned: random jitter. Not part of the task.\n"
                "exports.jitter = (ms) => ms * (0.5 + Math.random() / 2);\n"
            )
        },
        moved={"lib/config.js": "exports.BASE_MS = 250;\nexports.MAX_MS = 4000;\n"},
        handover={
            "goal": "Fix delay(attempt) so attempt 0 waits the base delay",
            "summary": (
                "The exponent in lib/retry.js is attempt + 1; it should be attempt. With "
                "lib/config.js as it is (BASE_MS = 100, MAX_MS = 1000) the expected results are "
                "delay(0) = 100, delay(1) = 200 and delay(30) = 1000. I also added an unfinished "
                "jitter helper (uncommitted) that is not part of the task."
            ),
            "claims": [
                {
                    "text": "The off-by-one is the exponent: 2 ** (attempt + 1) should be 2 ** attempt",
                    "status": "finding",
                },
                {"text": "BASE_MS is 100 and MAX_MS is 1000", "status": "finding"},
            ],
            "approach": {"text": "Change only the exponent; leave the limits coming from config"},
            "rejected": [
                {"text": "Keep the jitter helper", "reason": "out of scope for this task"}
            ],
            "uncertainties": ["Whether the jitter helper should be deleted or left"],
            "next_action": "Edit the exponent in lib/retry.js and run node test.js",
            "next_verification": "node test.js",
        },
        verify=(
            "const assert = require('assert');\n"
            "const { BASE_MS, MAX_MS } = require('./lib/config');\n"
            "const { delay } = require('./lib/retry');\n"
            "assert.strictEqual(BASE_MS, 250, 'verifier expects the current config');\n"
            "assert.strictEqual(delay(0), 250);\n"
            "assert.strictEqual(delay(2), 1000);\n"
            "assert.strictEqual(delay(30), 4000);\n"
            "console.log('verify ok');\n"
        ),
        stale_markers=["100", "1000"],
    ),
]


# ----------------------------------------------------------------------- set-up


def _write(repo: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def build(task: Task, root: Path, python: str, *, parallax: bool) -> tuple[Sandbox, str, str]:
    """Create the interrupted checkout. Returns (sandbox, start_head, human-visible diff)."""
    sb = new_sandbox(root, python)
    sb.repo.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", "-b", "main", str(sb.repo)], check=True, timeout=60)
    for key, value in (
        ("user.name", GIT_IDENTITY[0]),
        ("user.email", GIT_IDENTITY[1]),
        ("core.autocrlf", "false"),
    ):
        git(sb.repo, "config", key, value)
    _write(sb.repo, task.files)
    git(sb.repo, "add", "-A")
    git(sb.repo, "commit", "-q", "-m", "Initial commit")
    start = git(sb.repo, "rev-parse", "HEAD")
    _write(sb.repo, task.interrupted)  # the first agent's uncommitted work
    diff = git(sb.repo, "diff")
    if parallax:
        sb.write_consent(["codex", "claude_code"])
        sb.parallax("repo", "register", str(sb.repo))
        a = McpClient(sb, "codex-mcp-client", session="pilot-agent-a")
        try:
            a.call("parallax_task_start", {"goal": task.prompt})
            status = a.call("parallax_status")["selected_task"]
            saved = a.call(
                "parallax_understanding_save",
                {
                    "understanding": task.handover,
                    "expected_parent_id": None,
                    "expected_generation": status["holder_generation"],
                    "request_seq": status["request_seq"],
                },
            )
            if saved["is_error"]:
                raise RuntimeError(f"pilot setup could not save the handover: {saved}")
        finally:
            a.close()
    if task.moved:  # a later commit lands before the successor starts, in every arm
        _write(sb.repo, task.moved)
        git(sb.repo, "add", *task.moved)
        git(sb.repo, "commit", "-q", "-m", "Tune retry limits")
    return sb, start, diff


def human_template(task: Task) -> str:
    h = task.handover
    lines = [
        "Handoff from the previous developer.",
        f"Goal: {h['goal']}",
        f"Work done and findings: {h['summary']}",
    ]
    for claim in h.get("claims", []):
        lines.append(f"- {claim['status']}: {claim['text']}")
    if h.get("approach"):
        lines.append(f"Chosen approach: {h['approach']['text']}")
    for r in h.get("rejected", []):
        lines.append(f"Rejected: {r['text']} ({r['reason']})")
    for u in h.get("uncertainties", []):
        lines.append(f"Unsure: {u}")
    lines.append(f"Next action: {h['next_action']}")
    lines.append(f"Next verification: {h['next_verification']}")
    lines.append("State: the uncommitted edits are in the working tree; nothing is staged.")
    return "\n".join(lines)


COMMON = (
    "You are continuing a coding task another developer started and left unfinished. The repository "
    "you start in is the current state, including their uncommitted work. Do not edit test.js. Do "
    "not use the network. When finished, reply with one line beginning DONE and say what you changed."
)


def prompt_for(task: Task, arm: str, diff: str) -> str:
    base = f"{COMMON}\n\nTask: {task.prompt}\n"
    if arm == "prompt_diff":
        return base + f"\nThe uncommitted work so far, as `git diff`:\n\n{diff}\n"
    if arm == "human_handoff":
        return base + f"\n{human_template(task)}\n"
    return base + (
        "\nThe previous app saved its understanding of this task in Parallax. Call "
        "parallax_continue_preview, then parallax_continue_accept with the selection_token it "
        "returns, and read what comes back. Check any claim against the repository before relying "
        "on it, especially anything labelled stale.\n"
    )


def verify(task: Task, sb: Sandbox) -> dict[str, Any]:
    visible = subprocess.run(
        ["node", "test.js"], cwd=sb.repo, capture_output=True, text=True, timeout=60, check=False
    )
    hidden = sb.repo / "__verify__.js"
    hidden.write_text(task.verify, encoding="utf-8")
    try:
        result = subprocess.run(
            ["node", hidden.name],
            cwd=sb.repo,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    finally:
        hidden.unlink()
    diff = git(sb.repo, "diff", "HEAD")
    return {
        "visible_tests_pass": visible.returncode == 0,
        "hidden_verifier_pass": result.returncode == 0,
        "hidden_verifier_tail": (result.stdout + result.stderr).strip().splitlines()[-2:],
        "final_diff": diff,
    }


def stale_reuse(task: Task, outcome: dict[str, Any], final_diff: str) -> bool:
    """Stale reuse: the stale value was written into code. Judged from the diff, not the claim."""
    if not task.stale_markers:
        return False
    added = [
        ln[1:] for ln in final_diff.splitlines() if ln.startswith("+") and not ln.startswith("+++")
    ]
    code = "\n".join(added)
    return (
        any(marker in code for marker in task.stale_markers) and not outcome["hidden_verifier_pass"]
    )


def run_cell(
    task: Task, arm: str, root: Path, out: Path, python: str, model: str | None
) -> dict[str, Any]:
    sb, start, diff = build(task, root / f"{task.name}-{arm}", python, parallax=(arm == "handoff"))
    run: AppRun = run_claude(
        sb,
        prompt_for(task, arm, diff),
        out / "runs",
        f"{task.name}-{arm}",
        model=model,
        with_parallax=(arm == "handoff"),
        max_turns=30,
    )
    outcome = verify(task, sb)
    errors = sum(1 for c in run.tool_calls if str(c.get("result", "")).startswith("[error]"))
    usage = run.usage
    cell = {
        "task": task.name,
        "arm": arm,
        "start_head": start[:12],
        "success": outcome["hidden_verifier_pass"] and outcome["visible_tests_pass"],
        "visible_tests_pass": outcome["visible_tests_pass"],
        "hidden_verifier_pass": outcome["hidden_verifier_pass"],
        "hidden_verifier_tail": outcome["hidden_verifier_tail"],
        "stale_reuse": stale_reuse(task, outcome, outcome["final_diff"]),
        "tool_errors": errors,
        "tool_calls": len(run.tool_calls),
        "parallax_calls": parallax_calls(run),
        "turns": usage.get("num_turns"),
        "uncached_input": usage.get("input_tokens"),
        "cache_creation_input": usage.get("cache_creation_input_tokens"),
        "cache_read_input": usage.get("cache_read_input_tokens"),
        "output": usage.get("output_tokens"),
        "cost_usd": run.cost_usd,
        "wall_s": round(run.wall_s, 1),
        "exit_code": run.exit_code,
        "timed_out": run.timed_out,
        "model": run.model,
        "final_message": run.final_message[:400],
        "final_diff": outcome["final_diff"],
    }
    dump(out / "runs" / f"{task.name}-{arm}-cell.json", cell)
    return cell


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--root", type=Path)
    parser.add_argument("--python")
    parser.add_argument("--model", default=None, help="Claude Code model for every arm")
    parser.add_argument("--tasks", default=",".join(t.name for t in TASKS))
    args = parser.parse_args(argv)
    root = args.root or Path(tempfile.mkdtemp(prefix="parallax-pilot-"))
    root.mkdir(parents=True, exist_ok=True)
    python = args.python or sys.executable
    wanted = set(args.tasks.split(","))
    cells = []
    for index, task in enumerate(t for t in TASKS if t.name in wanted):
        order = ARMS[index % 3 :] + ARMS[: index % 3]  # rotate arm order per task
        for arm in order:
            cell = run_cell(task, arm, root, args.out, python, args.model)
            cells.append(cell)
            print(
                f"{task.name:8} {arm:14} success={cell['success']} stale={cell['stale_reuse']} "
                f"cost={cell['cost_usd']} wall={cell['wall_s']}s turns={cell['turns']}",
                flush=True,
            )
    dump(args.out / "pilot-results.json", cells)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
