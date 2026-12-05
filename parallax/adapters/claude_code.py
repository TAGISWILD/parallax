"""Claude Code adapter (P1 S06).

Payload shapes follow the hook payloads PRISM handles in production
(``prism/hooks/runner.py``): ``session_id``, ``transcript_path``, ``cwd``,
``hook_event_name``, ``permission_mode``, ``tool_name``, ``tool_input``,
``tool_response``. The manifest is PROVISIONAL until P3 S01/S02 pin versions and
record fixtures; replace it, do not extend it by guesswork.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any, ClassVar

from parallax.adapters.base import BaseAdapter, command_fields, mapping, plan_json, string
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.records import CapturedEvent, EventKind, Outcome

EDIT_TOOLS = {
    "Edit": "file_path",
    "Write": "file_path",
    "MultiEdit": "file_path",
    "NotebookEdit": "notebook_path",
}
COMMAND_TOOLS = frozenset({"Bash"})
PLAN_TOOLS = frozenset({"TodoWrite"})

MANIFEST_V2 = CapabilityManifest(
    adapter="claude_code",
    version="2",
    events={
        EventKind.SESSION_STARTED: "yes",
        EventKind.PROMPT_SUBMITTED: "yes",
        EventKind.TOOL_COMPLETED: "yes",
        EventKind.FILE_EDITED: "yes",
        EventKind.PLAN_UPDATED: "yes",
        EventKind.COMMAND_FINISHED: "yes",
        EventKind.TURN_STOPPED: "yes",
        EventKind.TURN_FAILED: "unknown",
        EventKind.COMPACTING: "yes",
        EventKind.SESSION_ENDED: "yes",
    },
    session_identity="stable",
    event_ids="none",
    ordering="unknown",
    known_omissions=(
        "edits made outside tool calls (shell redirection, external editors)",
        "hook runs that time out or are killed leave no record",
        "subagent-internal activity",
        "Bash exit codes are absent from some payloads",
    ),
    delivery={"session_start": "yes", "prompt": "yes", "post_tool": "unknown"},
    payload_limit=None,
    shutdown="kill: no hook fires; rate limit: StopFailure only where the version emits it (unverified)",
    fixtures=("tests/parallax/fixtures/adapters/claude_code/2",),
)


def _todos(tool_input: Mapping[str, Any]) -> list[tuple[str, str]]:
    items = []
    for todo in tool_input.get("todos") or []:
        if isinstance(todo, Mapping) and (text := string(todo.get("content"))):
            items.append((str(todo.get("status") or "unknown"), text))
    return items


def _rate_limited(payload: Mapping[str, Any]) -> bool:
    """Only an explicit, structured signal counts; error *text* is never parsed."""
    error = payload.get("error")
    kind = mapping(error).get("type") if isinstance(error, Mapping) else payload.get("error_type")
    return kind in ("rate_limit", "rate_limit_error")


class ClaudeCodeAdapter(BaseAdapter):
    name = "claude_code"
    manifests: ClassVar[Mapping[str, CapabilityManifest]] = {"2": MANIFEST_V2}
    version_keys = ("claude_code_version", "version")

    def normalise(self, hook_name: str, payload: Mapping[str, Any]) -> list[CapturedEvent]:
        ref = self.session_ref(payload)
        base: dict[str, Any] = {"adapter_session_ref": ref}
        if hook_name == "SessionStart":
            return [self.event(EventKind.SESSION_STARTED, base)]
        if hook_name == "UserPromptSubmit":
            return [self.event(EventKind.PROMPT_SUBMITTED, base)]
        if hook_name == "Stop":
            return [self.event(EventKind.TURN_STOPPED, base)]
        if hook_name == "StopFailure":
            return [
                self.event(EventKind.TURN_FAILED, {**base, "rate_limited": _rate_limited(payload)})
            ]
        if hook_name == "PreCompact":
            return [self.event(EventKind.COMPACTING, base)]
        if hook_name == "SessionEnd":
            return [self.event(EventKind.SESSION_ENDED, base)]
        if hook_name in ("PostToolUse", "PostToolUseFailure"):
            return self._tool(payload, base, failed=hook_name == "PostToolUseFailure")
        return []

    def _tool(
        self, payload: Mapping[str, Any], base: dict[str, Any], *, failed: bool
    ) -> list[CapturedEvent]:
        tool = string(payload.get("tool_name"))
        if tool is None:
            return []
        tool_input = mapping(payload.get("tool_input"))
        response = payload.get("tool_response")
        if tool in EDIT_TOOLS:
            path = string(tool_input.get(EDIT_TOOLS[tool]))
            outcome = Outcome.FAILED if failed else Outcome.OK
            fields = {**base, "tool": tool, "target_path": path, "outcome": outcome.value}
            return [self.event(EventKind.FILE_EDITED, fields)]
        if tool in COMMAND_TOOLS:
            command = tool_input.get("command")
            if not isinstance(command, str):
                return [self.event(EventKind.TOOL_COMPLETED, {**base, "tool": tool})]
            fields = command_fields(command, response, failed_hook=failed, tool=tool)
            return [self.event(EventKind.COMMAND_FINISHED, {**base, **fields})]
        if tool in PLAN_TOOLS:
            fields = {**base, "tool": tool, "plan_items": plan_json(_todos(tool_input))}
            return [self.event(EventKind.PLAN_UPDATED, fields)]
        outcome = Outcome.FAILED if failed else Outcome.OK
        return [
            self.event(EventKind.TOOL_COMPLETED, {**base, "tool": tool, "outcome": outcome.value})
        ]

    def render_delivery(self, hook_name: str, text: str) -> str | None:
        if hook_name not in ("SessionStart", "UserPromptSubmit"):
            return None
        return json.dumps(
            {"hookSpecificOutput": {"hookEventName": hook_name, "additionalContext": text}}
        )
