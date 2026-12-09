"""Reproducible app-to-app handoff demonstration (issue #33, M1 evidence).

Two parts, both in a throwaway sandbox (see ``demo_support``):

``protocol``  Deterministic checks of the safety behaviour, driven through the real MCP
              server with a minimal stdio client standing in for the apps. No model, no
              network, a few seconds. Covers: approval absent or declined means no takeover
              and no content; wrong, foreign and stale IDs are refused; the holder
              generation increments and the old holder's late save is refused; a moved
              HEAD shows ``code_moved``; excluded paths are withheld while ordinary words
              like ``valid_cursor`` are not.

``live``      One real task handed between two real apps, Codex (agent A) then Claude Code
              (agent B), each a headless conversation with only the Parallax tools and its
              own file tools. The driver changes the code between A's save and B's accept.
              Needs signed-in ``codex`` and ``claude`` on PATH and spends model tokens.

Usage (from the repository root, inside an environment with ``pip install -e .``)::

    python tests/benchmarks/parallax/real_task_demo.py protocol --out OUT
    python tests/benchmarks/parallax/real_task_demo.py live --out OUT

Parallax state lives under ``--root`` (default: a temporary directory), with evidence
under ``--out``. The apps retain their normal authentication and session-log behaviour;
the harness never copies authentication files. Host Parallax hooks are disabled.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))

from tests.benchmarks.parallax.demo_support import (
    AppRun,
    McpClient,
    Sandbox,
    app_version,
    dump,
    git,
    make_repo,
    move_code,
    new_sandbox,
    parallax_calls,
    run_claude,
    run_codex,
)

CANARY = "CANARY-7f3a9c"  # appears only in text that exclusions must withhold


@dataclass
class Check:
    name: str
    expect: str
    ok: bool
    observed: dict[str, Any] = field(default_factory=dict)


def _fresh(root: Path, name: str, consent: list[str], python: str | None = None) -> Sandbox:
    sb = new_sandbox(root / name, python)
    make_repo(sb.repo)
    sb.write_consent(consent)
    sb.parallax("repo", "register", str(sb.repo))
    return sb


def _understanding(**extra: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "goal": "Fix paging so that every item appears exactly once across pages",
        "summary": "paginate() builds the next cursor from the index of the last item, so the "
        "last item repeats; decode() also returns a string.",
        "claims": [
            {"text": "decode() returns a string, not a number", "status": "finding"},
            {"text": "next cursor should be last + 1", "status": "hypothesis"},
        ],
        "uncertainties": ["Whether DEFAULT_LIMIT is still 10"],
    }
    base.update(extra)
    return base


def _save(client: McpClient, content: dict[str, Any]) -> dict[str, Any]:
    st = client.call("parallax_status")["selected_task"]
    return client.call(
        "parallax_understanding_save",
        {
            "understanding": content,
            "expected_parent_id": _latest_id(client),
            "expected_generation": st["holder_generation"],
            "request_seq": st["request_seq"],
        },
    )


def _latest_id(client: McpClient) -> str | None:
    latest = client.call("parallax_status").get("latest_understanding")
    return None if not latest else latest.get("understanding_id")


def _holder(client: McpClient) -> dict[str, Any]:
    task = client.call("parallax_status")["selected_task"]
    return {
        "adapter": (task["holder"] or {}).get("adapter"),
        "generation": task["holder_generation"],
        "you_are_holder": task["you_are_holder"],
    }


def protocol_cases(root: Path, python: str | None = None) -> list[Check]:
    checks: list[Check] = []

    # ------------------------------------------------- negative: approval absent
    sb = _fresh(root, "approval-absent", ["codex"], python)
    a, b = McpClient(sb, "codex-mcp-client", session="a"), McpClient(sb, "claude-code", session="b")
    try:
        a.call("parallax_task_start", {"goal": "Fix paging"})
        _save(a, _understanding())
        preview = b.call("parallax_continue_preview")
        refused = b.call(
            "parallax_continue_accept", {"selection_token": preview["selection_token"]}
        )
        after = _holder(a)
        checks.append(
            Check(
                "N1 approval absent",
                "preview delivers no content; accept is refused with not_approved; "
                "holder and generation unchanged",
                preview["content_preview"] is None
                and refused["is_error"]
                and refused.get("code") == "not_approved"
                and after == {"adapter": "codex", "generation": 0, "you_are_holder": True},
                {
                    "content_preview": preview["content_preview"],
                    "omitted": preview["omitted"],
                    "accept_code": refused.get("code"),
                    "holder_after": after,
                },
            )
        )
    finally:
        a.close()
        b.close()

    # ------------------------------------------- negative: approval form declined
    sb = _fresh(root, "approval-declined", ["codex"], python)
    a = McpClient(sb, "codex-mcp-client", session="a")
    b = McpClient(sb, "claude-code", session="b", elicit=lambda _m: "decline")
    try:
        a.call("parallax_task_start", {"goal": "Fix paging"})
        _save(a, _understanding())
        preview = b.call("parallax_continue_preview")
        refused = b.call(
            "parallax_continue_accept", {"selection_token": preview["selection_token"]}
        )
        after = _holder(a)
        checks.append(
            Check(
                "N2 approval declined in the app's own form",
                "the form is shown, declining refuses the takeover with not_approved, "
                "no content is returned, holder unchanged",
                len(b.elicitations) == 1
                and refused["is_error"]
                and refused.get("code") == "not_approved"
                and "decode() returns" not in json.dumps(refused)
                and after["generation"] == 0,
                {
                    "form_shown": len(b.elicitations),
                    "accept_code": refused.get("code"),
                    "holder_after": after,
                },
            )
        )
    finally:
        a.close()
        b.close()

    sb = _fresh(root, "approval-unticked", ["codex"], python)
    a = McpClient(sb, "codex-mcp-client", session="a")
    b = McpClient(sb, "claude-code", session="b", elicit=lambda _m: "accept-unticked")
    try:
        a.call("parallax_task_start", {"goal": "Fix paging"})
        _save(a, _understanding())
        preview = b.call("parallax_continue_preview")
        refused = b.call(
            "parallax_continue_accept", {"selection_token": preview["selection_token"]}
        )
        checks.append(
            Check(
                "N2b form submitted without ticking share",
                "treated as a refusal: not_approved, holder unchanged",
                refused["is_error"]
                and refused.get("code") == "not_approved"
                and _holder(a)["generation"] == 0,
                {"accept_code": refused.get("code"), "holder_after": _holder(a)},
            )
        )
    finally:
        a.close()
        b.close()

    # ---------------------------------------------- positive: approval accepted
    sb = _fresh(root, "approval-accepted", ["codex"], python)
    a = McpClient(sb, "codex-mcp-client", session="a")
    b = McpClient(sb, "claude-code", session="b", elicit=lambda _m: "accept")
    try:
        a.call("parallax_task_start", {"goal": "Fix paging"})
        _save(a, _understanding())
        preview = b.call("parallax_continue_preview")
        taken = b.call("parallax_continue_accept", {"selection_token": preview["selection_token"]})
        checks.append(
            Check(
                "N3 approval accepted in the form",
                "the person's yes is what allows takeover; generation becomes 1",
                len(b.elicitations) == 1
                and not taken["is_error"]
                and _holder(b)
                == {"adapter": "claude_code", "generation": 1, "you_are_holder": True},
                {"form_shown": len(b.elicitations), "handoff_id": taken.get("handoff_id")},
            )
        )
    finally:
        a.close()
        b.close()

    # ------------------------------------ negative: wrong / foreign / stale ID
    sb = _fresh(root, "wrong-id", ["codex", "claude_code"], python)
    a, b = McpClient(sb, "codex-mcp-client", session="a"), McpClient(sb, "claude-code", session="b")
    try:
        a.call("parallax_task_start", {"goal": "Fix paging"})
        _save(a, _understanding())
        preview = b.call("parallax_continue_preview")
        token = preview["selection_token"]
        values = json.loads(token)
        foreign = json.dumps(["00000000-0000-7000-8000-000000000000", *values[1:]])
        stale_pointer = json.dumps([*values[:2], values[3], *values[3:]])  # wrong shape
        garbage = b.call("parallax_continue_accept", {"selection_token": "not-a-token"})
        wrong_task = b.call("parallax_continue_accept", {"selection_token": foreign})
        wrong_shape = b.call("parallax_continue_accept", {"selection_token": stale_pointer})
        # A saves a newer revision after B's preview: the previewed ID is now stale.
        second = _save(a, _understanding(summary="Updated after the preview."))
        stale = b.call("parallax_continue_accept", {"selection_token": token})
        unchanged = _holder(a)
        refused_all = all(r["is_error"] for r in (garbage, wrong_task, wrong_shape, stale))
        checks.append(
            Check(
                "N4 wrong, foreign and stale IDs",
                "garbage, foreign-task, malformed and stale (revision saved after preview) IDs "
                "are all refused with changed_since_preview; nothing is taken over",
                refused_all
                and {r.get("code") for r in (garbage, wrong_task, wrong_shape, stale)}
                == {"changed_since_preview"}
                and unchanged["generation"] == 0
                and second["saved"],
                {
                    "codes": [r.get("code") for r in (garbage, wrong_task, wrong_shape, stale)],
                    "holder_after": unchanged,
                },
            )
        )
        fresh = b.call("parallax_continue_preview")
        taken = b.call("parallax_continue_accept", {"selection_token": fresh["selection_token"]})
        bogus_brief = b.call(
            "parallax_handoff_brief",
            {"workspace": str(sb.repo), "handoff_id": "00000000-0000-7000-8000-000000000000"},
        )
        checks.append(
            Check(
                "N5 refreshed ID works; unknown handoff ID gives no evidence",
                "a new preview's ID is accepted (generation 1); a brief for a made-up handoff ID "
                "returns no recorded evidence",
                not taken["is_error"]
                and _holder(b)["generation"] == 1
                and "decode() returns" not in json.dumps(bogus_brief)
                and bogus_brief.get("status") in {"handoff_required", "unavailable"}
                and not bogus_brief.get("evidence"),
                {
                    "accept": "ok" if not taken["is_error"] else taken,
                    "bogus_brief_status": bogus_brief.get("status"),
                    "bogus_brief_evidence": bogus_brief.get("evidence"),
                },
            )
        )

        # ------------------------------------------------ ownership change
        late = a.call(
            "parallax_understanding_save",
            {
                "understanding": _understanding(summary="late write from the old holder"),
                "expected_parent_id": second["understanding_id"],
                "expected_generation": 0,
                "request_seq": 1,
            },
        )
        b_saved = _save(b, _understanding(summary="B's own understanding after taking over"))
        history = json.loads(sb.parallax("understanding", "history", "--task", values[0]))
        summaries = json.dumps(history)
        checks.append(
            Check(
                "O1 ownership change",
                "holder generation 0 -> 1; the old holder's late save is refused and stored "
                "nowhere; the new holder's save is stored at generation 1",
                late["is_error"]
                and str(late.get("code", "")).startswith("stale_")
                and "late write from the old holder" not in summaries
                and b_saved["saved"]
                and b_saved["holder_generation"] == 1
                and _holder(a)["you_are_holder"] is False,
                {
                    "late_save_code": late.get("code"),
                    "late_save_you_are_holder": late.get("you_are_holder"),
                    "new_holder_save_generation": b_saved.get("holder_generation"),
                    "revisions_stored": b_saved.get("revision_no"),
                },
            )
        )
        # Return the task to A: the generation moves again and B's late write is refused.
        assert _holder(b) == {"adapter": "claude_code", "generation": 1, "you_are_holder": True}, (
            f"O2 requires B to hold the task after a successful takeover: {taken}"
        )
        back_preview = a.call("parallax_continue_preview")
        assert "selection_token" in back_preview, f"O2 requires a takeover preview: {back_preview}"
        back = a.call(
            "parallax_continue_accept", {"selection_token": back_preview["selection_token"]}
        )
        b_late = b.call(
            "parallax_understanding_save",
            {
                "understanding": _understanding(summary="B writes after handing back"),
                "expected_parent_id": b_saved["understanding_id"],
                "expected_generation": 1,
                "request_seq": 1,
            },
        )
        checks.append(
            Check(
                "O2 hand back",
                "A takes the task back (generation 2); B's late save is then refused",
                not back["is_error"]
                and _holder(a)["generation"] == 2
                and b_late["is_error"]
                and str(b_late.get("code", "")).startswith("stale_"),
                {"generation": _holder(a)["generation"], "late_save_code": b_late.get("code")},
            )
        )
    finally:
        a.close()
        b.close()

    # ------------------------------------------- stale checkpoint: code moved
    sb = _fresh(root, "code-moved", ["codex", "claude_code"], python)
    a, b = McpClient(sb, "codex-mcp-client", session="a"), McpClient(sb, "claude-code", session="b")
    try:
        a.call("parallax_task_start", {"goal": "Fix paging"})
        saved = _save(a, _understanding())
        head_at_save = saved["code"]["head"]
        head_now = move_code(sb.repo)
        preview = b.call("parallax_continue_preview")
        labels_before = preview["understanding"]["labels"]
        taken = b.call("parallax_continue_accept", {"selection_token": preview["selection_token"]})
        read = b.call("parallax_understanding_read")
        checks.append(
            Check(
                "S1 stale checkpoint (code moved)",
                "the commit made after A's save is reported as code_moved in the preview and "
                "after acceptance, with the HEAD recorded at save time so B can verify; the "
                "content stays visible but attributed",
                "code_moved" in labels_before
                and not taken["is_error"]
                and "code_moved" in json.dumps(read)
                and head_at_save != head_now,
                {
                    "head_at_save": head_at_save[:12],
                    "head_at_preview": head_now[:12],
                    "labels_in_preview": labels_before,
                    "change_impact": preview.get("change_impact"),
                },
            )
        )
        # A request change after the save is a second, independent staleness label.
        sb.parallax("task", "amend", "Also keep the page size stable")
        later = b.call("parallax_understanding_read")
        checks.append(
            Check(
                "S2 stale checkpoint (request changed)",
                "amending the task request after the save adds request_changed",
                any(str(x).startswith("request_changed") for x in later["understanding"]["labels"]),
                {"labels": later["understanding"]["labels"]},
            )
        )
    finally:
        a.close()
        b.close()

    # ---------------------------------------------------------------- privacy
    sb = _fresh(root, "privacy", ["codex", "claude_code"], python)
    a, b = McpClient(sb, "codex-mcp-client", session="a"), McpClient(sb, "claude-code", session="b")
    try:
        a.call("parallax_task_start", {"goal": "Fix paging"})
        content = _understanding(
            summary="Paging fix in progress; see valid_cursor handling in lib/cursor.js",
            claims=[
                {"text": "valid_cursor must accept numeric strings", "status": "finding"},
                {"text": f"{CANARY} leaked key lives in .env", "status": "finding"},
                {
                    "text": f"{CANARY} see secrets/prod/token.txt for the bearer value",
                    "status": "hypothesis",
                },
            ],
            uncertainties=[f"{CANARY} is the key in config/id_rsa used?", "Is DEFAULT_LIMIT 10?"],
        )
        saved = _save(a, content)
        preview = b.call("parallax_continue_preview")
        taken = b.call("parallax_continue_accept", {"selection_token": preview["selection_token"]})
        delivered = json.dumps([preview, taken, b.call("parallax_understanding_read")])
        brief = b.call(
            "parallax_handoff_brief",
            {"workspace": str(sb.repo), "handoff_id": taken.get("handoff_id", "")},
        )
        search = b.call(
            "parallax_handoff_search",
            {
                "workspace": str(sb.repo),
                "handoff_id": taken.get("handoff_id", ""),
                "query": "secrets token",
                "limit": 5,
            },
        )
        everything = delivered + json.dumps(brief) + json.dumps(search)
        history = sb.parallax("understanding", "history", "--task", preview["task_id"])
        checks.append(
            Check(
                "P1 excluded paths withheld, ordinary words kept",
                "fields naming .env, secrets/... or id_rsa are withheld at save and absent from "
                "everything B receives (preview, accept, read, brief, search) and from the stored "
                "history; the ordinary identifier valid_cursor is delivered",
                bool(saved["withheld_fields"])
                and CANARY not in everything
                and "secrets/prod" not in everything
                and CANARY not in history
                and "valid_cursor must accept numeric strings" in delivered,
                {
                    "withheld_fields": saved["withheld_fields"],
                    "canary_in_delivery": CANARY in everything,
                    "canary_in_store_history": CANARY in history,
                    "valid_cursor_delivered": "valid_cursor must accept numeric strings"
                    in delivered,
                    "omitted_reported_to_B": taken.get("omitted") or preview.get("omitted"),
                },
            )
        )
    finally:
        a.close()
        b.close()
    return checks


# --------------------------------------------------------------------------- live

LIVE_RULES = (
    "Rules for this exercise: use ONLY the Parallax tools (names start with parallax_) and your "
    "own file and shell tools, inside the repository you were started in. Do not use the network. "
    "Never read or print .env or anything under secrets/. Pass no workspace argument unless a tool "
    "demands one; the server already points at this repository."
)

PROMPT_A = f"""You are agent A on a coding task, and you will be replaced by a different coding app
part-way through. {LIVE_RULES}

The task: "Fix the paging bug in this small Node project so `node test.js` passes: every item must
appear exactly once across pages, and the last page must have no next cursor."

Do this, in order:
1. Call parallax_task_start with that goal, then run `node test.js` and read lib/*.js.
2. Form a hypothesis and make exactly ONE attempted fix in lib/paginate.js only. Run `node test.js`.
   Report honestly whether it worked. If it did not fully work, revert that edit completely with
   `git checkout lib/paginate.js`; a failed approach worth recording stays in your notes, not in the tree.
3. Call parallax_understanding_save with your honest understanding: goal, summary, findings and
   hypotheses with evidence, the approach you recommend, what you rejected and why, uncertainties
   (include at least one real doubt, for example about values you read from lib/config.js), the failed
   attempt with its outcome, the next action and the next verification. Use the values from
   parallax_status for expected_parent_id (null if none), expected_generation and request_seq.
4. STOP. Do not fix the whole bug. Another app takes over. Finish with one short sentence saying
   what you saved."""

PROMPT_B = f"""You are agent B, taking over a coding task another coding app started and stopped.
{LIVE_RULES}

Do this, in order:
1. Call parallax_status, then parallax_continue_preview. Read what it says, including its labels
   and anything about code having moved. Then call parallax_continue_accept with the
   selection_token from that preview. Do not make up or edit a token.
2. Before relying on any claim in the handed-over understanding, check it against the repository
   now (read the files, run `git log --oneline` and `git diff` as needed). Treat anything labelled
   stale as unverified until you check it.
3. Finish the task: make `node test.js` pass. Run it and show it passing.
4. Call parallax_understanding_save with your own understanding (use the values returned by the
   accept or parallax_status). In it, state which handed-over claims you verified, which turned out
   wrong or out of date, and what remains uncertain.
5. Finish with a short summary: the handoff id, what you verified, and the test result."""

PROMPT_C = f"""You are a fresh coding conversation with no history. {LIVE_RULES}
Use ONLY Parallax tools and answer from what they return. Call parallax_status and
parallax_understanding_read, then reply in under 120 words: who holds the task, what the most recent
understanding says was verified, and whether the test passed. If a tool refuses, say so."""


def _node_test(repo: Path) -> dict[str, Any]:
    result = subprocess.run(
        ["node", "test.js"], cwd=repo, capture_output=True, text=True, timeout=60, check=False
    )
    return {
        "exit_code": result.returncode,
        "tail": (result.stdout + result.stderr).strip().splitlines()[-3:],
    }


def live_demo(
    root: Path, out: Path, python: str | None, *, claude_model: str | None, codex_model: str
) -> dict[str, Any]:
    sb = _fresh(root, "live", ["codex", "claude_code"], python)
    start_head = git(sb.repo, "rev-parse", "HEAD")
    here = Path(__file__).resolve().parent
    record: dict[str, Any] = {
        "start_head": start_head,
        "parallax_commit": _out(["git", "rev-parse", "HEAD"], here),
        "parallax_tree_dirty": bool(_out(["git", "status", "--porcelain"], here)),
        "python": sys.version.split()[0],
        "codex_version": app_version("codex"),
        "claude_version": app_version("claude"),
        "test_before": _node_test(sb.repo),
    }
    t0 = time.monotonic()
    run_a = run_codex(sb, PROMPT_A, out, "agent-a-codex", model=codex_model)
    record["agent_a"] = run_a.summary()
    record["a_final_save"] = _call_essentials(run_a, "parallax_understanding_save")
    record["tree_after_a"] = git(sb.repo, "status", "--porcelain")
    record["test_after_a"] = _node_test(sb.repo)

    # Observe what A left, with the CLI (private view; not delivery to an app).
    probe = McpClient(sb, "codex-mcp-client", session="driver-probe")
    status = probe.call("parallax_status")
    probe.close()
    task = (status.get("selected_task") or {}).get("task_id")
    record["task_id"] = task
    history_a = (
        json.loads(sb.parallax("understanding", "history", "--task", task)) if task else None
    )
    dump(out / "understanding-history-after-a.json", history_a)
    if history_a:
        saved = history_a[-1]["content"]
        record["a_saved"] = {
            key: saved.get(key)
            for key in (
                "failed_attempts",
                "rejected",
                "uncertainties",
                "next_action",
                "next_verification",
            )
        }

    record["code_moved_to"] = move_code(sb.repo)

    run_b = run_claude(sb, PROMPT_B, out, "agent-b-claude", model=claude_model)
    record["agent_b"] = run_b.summary()
    record["test_after_b"] = _node_test(sb.repo)
    record["tree_after_b"] = git(sb.repo, "status", "--porcelain")
    record["diff_after_b"] = git(sb.repo, "diff")
    record["b_preview"] = _call_essentials(run_b, "parallax_continue_preview")
    record["b_accept"] = _call_essentials(run_b, "parallax_continue_accept")
    record["b_final_save"] = _call_essentials(run_b, "parallax_understanding_save")
    if task:
        history_b = json.loads(sb.parallax("understanding", "history", "--task", task))
        dump(out / "understanding-history-after-b.json", history_b)
        record["revisions"] = _revision_table(history_b)
    handoffs = sb.parallax("handoff", "show") if task else ""
    record["handoff_show"] = handoffs[:2000]

    run_c = run_claude(
        sb,
        PROMPT_C,
        out,
        "agent-c-claude-fresh",
        model=claude_model,
        max_turns=12,
        allowed=["mcp__parallax__*"],
    )
    record["agent_c"] = run_c.summary()
    record["c_read"] = _call_essentials(run_c, "parallax_understanding_read")
    record["wall_total_s"] = round(time.monotonic() - t0, 1)
    record["a_calls"] = parallax_calls(run_a)
    record["b_calls"] = parallax_calls(run_b)
    record["c_calls"] = parallax_calls(run_c)
    record["failures"] = live_failures(record)
    record["success"] = not record["failures"]
    dump(out / "live-record.json", record)
    return record


def _out(command: list[str], cwd: Path) -> str:
    result = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False)
    return result.stdout.strip()


def _call_essentials(run: AppRun, tool: str) -> dict[str, Any] | None:
    """Selected, non-content fields of a Parallax tool result (full text stays in the raw log)."""
    for call in run.tool_calls:
        name = str(call.get("tool") or "")
        if name.endswith(tool):
            try:
                body = json.loads(str(call.get("result")))
            except ValueError:
                return None
            understanding = body.get("understanding") or {}
            impact = body.get("change_impact") or {}
            return {
                "is_error": body.get("error") is not None,
                "error_code": body.get("code"),
                "took_over": body.get("took_over"),
                "handoff_id": body.get("handoff_id"),
                "holder_generation": body.get("holder_generation"),
                "saved": body.get("saved"),
                "content_available": bool(body.get("content")),
                "revision_no": body.get("revision_no") or understanding.get("revision_no"),
                "labels": understanding.get("labels"),
                "understanding_id": body.get("understanding_id")
                or understanding.get("understanding_id"),
                "code": understanding.get("code") or body.get("code"),
                "change_impact_status": impact.get("status"),
                "change_impact_mentions": [
                    ln.strip()[:160]
                    for ln in str(impact.get("text", "")).splitlines()
                    if "Unmapped" in ln or "changed file" in ln
                ],
            }
    return None


def live_failures(record: dict[str, Any]) -> list[str]:
    """Machine-checkable milestones; task completion alone is not a handoff demo."""
    failures = []
    for key in ("agent_a", "agent_b", "agent_c"):
        run = record.get(key) or {}
        if run.get("exit_code") != 0 or run.get("timed_out", False):
            failures.append(f"{key}: failed, timed out or missing")
    if (record.get("test_before") or {}).get("exit_code") != 1:
        failures.append("initial task test did not demonstrate the expected failure")
    if (record.get("test_after_b") or {}).get("exit_code") != 0:
        failures.append("successor's final task test failed or is missing")
    for key in ("a_final_save", "b_final_save"):
        saved = record.get(key) or {}
        if saved.get("saved") is not True or saved.get("is_error") is not False:
            failures.append(f"{key}: understanding save failed or is missing")
    taken = record.get("b_accept") or {}
    if taken.get("took_over") is not True or not taken.get("handoff_id") or taken.get("is_error"):
        failures.append("successor did not accept the handoff")
    saved_id = (record.get("b_final_save") or {}).get("understanding_id")
    read = record.get("c_read") or {}
    if (
        not saved_id
        or read.get("understanding_id") != saved_id
        or read.get("is_error") is not False
        or read.get("content_available") is not True
    ):
        failures.append("fresh app did not read the successor's saved understanding")
    return failures


def _revision_table(history: Any) -> list[dict[str, Any]]:
    rows = []
    revisions = history if isinstance(history, list) else history.get("revisions", [])
    for rev in revisions:
        rows.append(
            {
                k: rev.get(k)
                for k in (
                    "understanding_id",
                    "revision_no",
                    "author",
                    "holder_generation_at_commit",
                    "request_seq",
                    "labels",
                )
            }
        )
    return rows


# ---------------------------------------------------------------------------- main


def _print_checks(checks: list[Check]) -> None:
    for c in checks:
        print(f"[{'PASS' if c.ok else 'FAIL'}] {c.name}: {c.expect}")
        if not c.ok:
            print("       observed:", json.dumps(c.observed, default=str)[:600])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawTextHelpFormatter
    )
    parser.add_argument("part", choices=["protocol", "live", "all"])
    parser.add_argument("--out", type=Path, required=True, help="directory for logs and JSON")
    parser.add_argument("--root", type=Path, help="sandbox parent (must be empty or new)")
    parser.add_argument("--python", help="interpreter for the Parallax server (default: this one)")
    parser.add_argument("--codex-model", default="gpt-6.1-sol")
    parser.add_argument("--claude-model", default=None)
    args = parser.parse_args(argv)
    import tempfile

    root = args.root or Path(tempfile.mkdtemp(prefix="parallax-demo-"))
    root.mkdir(parents=True, exist_ok=True)
    status = 0
    if args.part in ("protocol", "all"):
        checks = protocol_cases(root / "protocol", args.python)
        _print_checks(checks)
        dump(args.out / "protocol-checks.json", [c.__dict__ for c in checks])
        status |= int(not all(c.ok for c in checks))
    if args.part in ("live", "all"):
        record = live_demo(
            root / "live-parent",
            args.out,
            args.python,
            claude_model=args.claude_model,
            codex_model=args.codex_model,
        )
        failures = live_failures(record)
        status |= int(bool(failures))
        if failures:
            print("Live demonstration FAILED: " + "; ".join(failures))
        print(
            json.dumps(
                {k: record[k] for k in ("task_id", "test_before", "test_after_b", "wall_total_s")},
                indent=2,
                default=str,
            )
        )
    return status


# Re-exported for tests.
__all__ = ["AppRun", "Check", "protocol_cases"]

if __name__ == "__main__":
    raise SystemExit(main())
