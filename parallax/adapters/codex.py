"""Codex adapter (P1 S07).

Hook events follow PRISM's Codex integration, verified against Codex 0.162:
``SessionStart``, ``UserPromptSubmit``, ``PostToolUse`` and ``Stop``. Codex reads
project hooks only for a trusted project and asks the user to review new hooks, so
capture starts only after that review (recorded in the manifest's omissions).
There is no failure or rate-limit hook: a stalled session is detected by inactivity
(``last_event_at``), never by an invented signal. The manifest is PROVISIONAL until
P3 pins versions and records fixtures.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any, ClassVar

from parallax.adapters.base import BaseAdapter, command_fields, mapping, plan_json, string
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.records import CapturedEvent, EventKind, Outcome

PATCH_FILE = re.compile(
    r"^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$", re.M
)
COMMAND_TOOLS = frozenset({"shell", "exec_command", "local_shell", "container.exec", "Bash"})
EDIT_TOOLS = frozenset({"Edit", "Write"})

MANIFEST_0_162 = CapabilityManifest(
    adapter="codex",
    version="0.162",
    events={
        EventKind.SESSION_STARTED: "yes",
        EventKind.PROMPT_SUBMITTED: "yes",
        EventKind.TOOL_COMPLETED: "unknown",
        EventKind.FILE_EDITED: "yes",
        EventKind.PLAN_UPDATED: "unknown",
        EventKind.COMMAND_FINISHED: "unknown",
        EventKind.TURN_STOPPED: "yes",
        EventKind.TURN_FAILED: "no",
        EventKind.COMPACTING: "no",
        EventKind.SESSION_ENDED: "no",
    },
    session_identity="stable",
    event_ids="none",
    ordering="unknown",
    known_omissions=(
        "hooks run only in a trusted project after the user reviews them (/hooks)",
        "no failure, rate-limit, compaction or session-end hook",
        "edits made outside apply_patch/Edit/Write",
        "hook runs that time out or are killed leave no record",
    ),
    delivery={"session_start": "yes", "prompt": "yes", "post_tool": "no"},
    payload_limit=None,
    shutdown="kill or rate limit: no hook fires; rely on inactivity (last_event_at)",
    fixtures=("tests/parallax/fixtures/adapters/codex/0.162",),
)


def _patch_text(tool_input: Mapping[str, Any]) -> str | None:
    for key in ("command", "input", "patch"):
        value = tool_input.get(key)
        if isinstance(value, list):
            value = "\n".join(str(v) for v in value)
        if isinstance(value, str) and "*** " in value:
            return value
    return None


def _command(tool_input: Mapping[str, Any]) -> str | Sequence[str] | None:
    for key in ("command", "cmd"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
        if isinstance(value, list) and value and all(isinstance(v, str) for v in value):
            return [str(v) for v in value]
    return None


def _plan(tool_input: Mapping[str, Any]) -> list[tuple[str, str]]:
    items = []
    for step in tool_input.get("plan") or []:
        if isinstance(step, Mapping) and (text := string(step.get("step"))):
            items.append((str(step.get("status") or "unknown"), text))
    return items


class CodexAdapter(BaseAdapter):
    name = "codex"
    manifests: ClassVar[Mapping[str, CapabilityManifest]] = {"0.162": MANIFEST_0_162}
    version_keys = ("codex_version", "cli_version", "version")

    def normalise(self, hook_name: str, payload: Mapping[str, Any]) -> list[CapturedEvent]:
        base: dict[str, Any] = {"adapter_session_ref": self.session_ref(payload)}
        if hook_name == "SessionStart":
            return [self.event(EventKind.SESSION_STARTED, base)]
        if hook_name == "UserPromptSubmit":
            return [self.event(EventKind.PROMPT_SUBMITTED, base)]
        if hook_name == "Stop":
            return [self.event(EventKind.TURN_STOPPED, base)]
        if hook_name == "PostToolUse":
            return self._tool(payload, base)
        return []

    def _tool(self, payload: Mapping[str, Any], base: dict[str, Any]) -> list[CapturedEvent]:
        tool = string(payload.get("tool_name"))
        if tool is None:
            return []
        tool_input = mapping(payload.get("tool_input"))
        response = payload.get("tool_response")
        if tool == "apply_patch" or (tool not in COMMAND_TOOLS and _patch_text(tool_input)):
            patch = _patch_text(tool_input) or ""
            paths = [m.group(1) or m.group(2) for m in PATCH_FILE.finditer(patch)]
            return [
                self.event(
                    EventKind.FILE_EDITED,
                    {**base, "tool": tool, "target_path": p, "outcome": Outcome.OK.value},
                )
                for p in dict.fromkeys(paths)
            ]
        if tool in EDIT_TOOLS:
            path = string(tool_input.get("file_path")) or string(tool_input.get("path"))
            fields = {**base, "tool": tool, "target_path": path, "outcome": Outcome.OK.value}
            return [self.event(EventKind.FILE_EDITED, fields)]
        if tool in COMMAND_TOOLS and (command := _command(tool_input)) is not None:
            fields = command_fields(command, response, failed_hook=False, tool=tool)
            return [self.event(EventKind.COMMAND_FINISHED, {**base, **fields})]
        if tool == "update_plan":
            fields = {**base, "tool": tool, "plan_items": plan_json(_plan(tool_input))}
            return [self.event(EventKind.PLAN_UPDATED, fields)]
        return [self.event(EventKind.TOOL_COMPLETED, {**base, "tool": tool})]

    def render_delivery(self, hook_name: str, text: str) -> str | None:
        # Codex adds SessionStart/UserPromptSubmit stdout to the context (as PRISM uses it).
        return text if hook_name in ("SessionStart", "UserPromptSubmit") else None
