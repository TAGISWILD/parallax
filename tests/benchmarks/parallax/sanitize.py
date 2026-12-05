"""Convert one private recorder JSONL into a shareable qualification scenario."""

from __future__ import annotations

import argparse
import json
import os
import re
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

# Unknown fields may themselves be filenames, environment keys or user text.
FIELDS = set(
    [
        "hook_event_name",
        "session_id",
        "sessionId",
        "conversation_id",
        "turn_id",
        "event_id",
        "offset",
        "cwd",
        "transcript_path",
        "transcriptPath",
        "host",
        "permission_mode",
        "tool_name",
        "tool_input",
        "tool_response",
        "tool_use_id",
        "toolUseId",
        "version",
        "claude_code_version",
        "codex_version",
        "cli_version",
        "prompt",
        "prompt_id",
        "last_assistant_message",
        "command",
        "cmd",
        "input",
        "patch",
        "file_path",
        "path",
        "notebook_path",
        "content",
        "old_string",
        "new_string",
        "stdout",
        "stderr",
        "exit_code",
        "exitCode",
        "returncode",
        "return_code",
        "interrupted",
        "error",
        "error_type",
        "type",
        "status",
        "step",
        "plan",
        "todos",
        "task_id",
        "subject",
        "description",
        "source",
        "reason",
    ]
)
HOOKS = set(
    [
        "SessionStart",
        "UserPromptSubmit",
        "PreToolUse",
        "PostToolUse",
        "PostToolUseFailure",
        "Stop",
        "StopFailure",
        "PreCompact",
        "PostCompact",
        "SessionEnd",
        "Notification",
        "TaskCreated",
        "MessageDisplay",
        "PostToolBatch",
    ]
)
TOOLS = set(
    [
        "Edit",
        "Write",
        "MultiEdit",
        "NotebookEdit",
        "Read",
        "Bash",
        "TodoWrite",
        "TaskCreate",
        "shell",
        "exec_command",
        "local_shell",
        "container.exec",
        "apply_patch",
        "update_plan",
    ]
)
ENUMS = {
    "error": {"rate_limit", "rate_limit_error"},
    "hook_event_name": HOOKS,
    "tool_name": TOOLS,
    "status": {"pending", "in_progress", "completed"},
    "type": {"rate_limit", "rate_limit_error"},
    "error_type": {"rate_limit", "rate_limit_error"},
    "source": {"startup", "resume", "clear", "compact"},
    "host": {"claude_code", "claude-code", "codex"},
}
COMMAND_WORDS = set(
    [
        "bash",
        "sh",
        "-c",
        "-lc",
        "python",
        "python3",
        "-m",
        "pytest",
        "npm",
        "test",
        "run",
        "go",
        "cargo",
        "unittest",
        "apply_patch",
    ]
)
SECRET = re.compile(
    r"sk-[\w-]+|gh[pousr]_[\w]+|github_pat_\w+|AKIA[A-Z0-9]{16}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|https?://|(?:/home/|/Users/|[A-Z]:[\\/]+Users[\\/])",
    re.I,
)
PATCH_PATH = re.compile(r"(\*\*\* (?:Add File: |Update File: |Delete File: |Move to: ))(.+)")


class Sanitizer:
    def __init__(self) -> None:
        self.aliases: dict[str, str] = {}

    def alias(self, value: str) -> str:
        if not value:
            return ""
        return self.aliases.setdefault(value, f"anon_{len(self.aliases) + 1}")

    def text(self, key: str, value: str) -> str:
        if value in ENUMS.get(key, set()):
            return value
        if key in {
            "version",
            "cli_version",
            "codex_version",
            "claude_code_version",
        } and re.fullmatch(r"\d+\.\d+\.\d+", value):
            return value
        if key in {"command", "cmd", "patch", "input"}:
            if value.startswith("*** Begin Patch"):
                lines = []
                for line in value.splitlines():
                    match = PATCH_PATH.fullmatch(line)
                    if match:
                        lines.append(match[1] + self.alias(match[2]))
                    elif line in {"*** Begin Patch", "*** End Patch", "@@"}:
                        lines.append(line)
                    else:
                        prefix = line[:1] if line[:1] in {"+", "-", " "} else ""
                        lines.append(prefix + self.alias(line[len(prefix) :]))
                return "\n".join(lines)
            if key in {"command", "cmd"}:
                return " ".join(w if w in COMMAND_WORDS else self.alias(w) for w in value.split())
        return self.alias(value)

    def clean(self, key: str, value: Any) -> Any:
        if isinstance(value, dict):
            return {k if k in FIELDS else self.alias(k): self.clean(k, v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.clean(key, item) for item in value]
        if isinstance(value, str):
            return self.text(key, value)
        if (
            isinstance(value, (float, int))
            and not isinstance(value, bool)
            and key not in {"offset", "exit_code", "exitCode", "return_code", "returncode"}
        ):
            return self.alias(str(value))
        return value


def sanitize(source: Path, destination: Path) -> None:
    if source.resolve() == destination.resolve():
        raise ValueError("raw and sanitized files must be distinct")
    cleaner = Sanitizer()
    start = None
    with tempfile.NamedTemporaryFile(
        dir=destination.parent, delete=False, mode="w", encoding="utf-8", newline="\n"
    ) as out:
        temp = Path(out.name)
    try:
        with (
            source.open(encoding="utf-8") as src,
            temp.open("w", encoding="utf-8", newline="\n") as dst,
        ):
            for number, line in enumerate(src, 1):
                try:
                    raw = json.loads(line)
                    payload = json.loads(raw["stdin"])
                    if not isinstance(payload, dict) or not isinstance(raw["hook"], str):
                        raise ValueError
                    moment = datetime.fromisoformat(raw["time"])
                    start = start or moment
                    record = {
                        "hook": cleaner.text("hook_event_name", raw["hook"]),
                        "elapsed_ms": round((moment - start).total_seconds() * 1000),
                        "payload": cleaner.clean("", payload),
                        "exit_code": cleaner.clean("exit_code", raw["exit_code"]),
                        "pid": cleaner.alias(str(raw["pid"])),
                        "parent_pid": cleaner.alias(str(raw["parent_pid"])),
                    }
                    output = json.dumps(record, ensure_ascii=True, allow_nan=False)
                    if SECRET.search(output):
                        raise ValueError
                except (ValueError, TypeError, KeyError) as exc:
                    raise ValueError(f"unsafe or malformed recording at row {number}") from exc
                dst.write(output + "\n")
        os.replace(temp, destination)
    finally:
        temp.unlink(missing_ok=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    sanitize(args.source, args.destination)
