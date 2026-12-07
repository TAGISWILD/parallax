"""Shared adapter machinery (P1 S06/S07).

Adapters turn one hook payload into normalised ``CapturedEvent`` values. The events
they return carry an empty ``session_id`` (the capture layer fills in the Parallax
session) and *raw* path values; ``capture.policy.apply_policy`` makes paths
root-relative and applies exclusions before anything is persisted. Commands are
minimised here, so a raw command never leaves the adapter.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from parallax.capture.policy import encode_scope, minimise_command
from parallax.contracts import clock
from parallax.contracts.adapters import CapabilityManifest
from parallax.contracts.records import CapturedEvent, EventKind, Outcome


def recorded_manifest(adapter: str, version: str | None = None) -> CapabilityManifest:
    filename = f"{adapter}-{version}.toml" if version else f"{adapter}.toml"
    with Path(__file__).with_name(filename).open("rb") as stream:
        data = tomllib.load(stream)
    data["events"] = {EventKind(k): v for k, v in data["events"].items()}
    data["fixtures"] = tuple(data["fixtures"])
    data["known_omissions"] = tuple(data["known_omissions"])
    data.setdefault("payload_limit", None)
    return CapabilityManifest(**data)


VERSIONS_FILE = "adapter-versions.json"
UNKNOWN_VERSION = "unknown"
_SEMVER = re.compile(r"\b(\d+\.\d+(?:\.\d+)?(?:[-+][0-9A-Za-z.-]+)?)\b")


def parse_version(text: str) -> str | None:
    match = _SEMVER.search(text)
    return match.group(1) if match else None


def cached_versions(store_root: Path | None) -> dict[str, str]:
    if store_root is None:
        return {}
    try:
        data = json.loads((store_root / VERSIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def record_version(store_root: Path, adapter: str, version: str) -> None:
    """Remember an installed adapter version (detected outside hooks, e.g. by the CLI)."""
    versions = cached_versions(store_root)
    versions[adapter] = version
    tmp = store_root / f"{VERSIONS_FILE}.{os.getpid()}.tmp"
    tmp.write_text(json.dumps(versions, sort_keys=True), encoding="utf-8")
    os.replace(tmp, store_root / VERSIONS_FILE)


def string(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def exit_code_of(response: object) -> int | None:
    for key in ("exit_code", "exitCode", "returncode", "return_code"):
        value = mapping(response).get(key)
        if isinstance(value, int) and not isinstance(value, bool):
            return value
    return None


def command_outcome(response: object, *, failed_hook: bool) -> tuple[Outcome, int | None]:
    """Outcome only from explicit signals; otherwise UNKNOWN (never assume success)."""
    data = mapping(response)
    code = exit_code_of(response)
    if data.get("interrupted") is True:
        return Outcome.INTERRUPTED, code
    if code is not None:
        return (Outcome.OK if code == 0 else Outcome.FAILED), code
    if failed_hook:
        return Outcome.FAILED, None
    return Outcome.UNKNOWN, None


def command_fields(
    command: str | Sequence[str], response: object, *, failed_hook: bool, tool: str
) -> dict[str, Any]:
    summary = minimise_command(command)
    outcome, code = command_outcome(response, failed_hook=failed_hook)
    fields: dict[str, Any] = {
        "tool": tool,
        "program": summary.program,
        "command_digest": summary.command_digest,
        "exit_code": code,
        "outcome": outcome.value,
    }
    if summary.test_scope is not None:
        fields["test_scope"] = encode_scope(summary.test_scope)
    return fields


def plan_json(items: Sequence[tuple[str, str]]) -> str:
    return json.dumps([list(i) for i in items], ensure_ascii=False)


class BaseAdapter:
    name: str = ""
    manifests: ClassVar[Mapping[str, CapabilityManifest]] = {}
    version_keys: tuple[str, ...] = ("version",)

    def __init__(self, store_root: Path | None = None) -> None:
        self.store_root = store_root

    def manifest(self, version: str) -> CapabilityManifest | None:
        return self.manifests.get(version)

    def detect_version(self, payload: Mapping[str, Any]) -> str:
        for key in self.version_keys:
            value = string(payload.get(key))
            if value and (parsed := parse_version(value)):
                return parsed
        env = os.environ.get(f"PARALLAX_{self.name.upper()}_VERSION")
        if env and (parsed := parse_version(env)):
            return parsed
        return cached_versions(self.store_root).get(self.name, UNKNOWN_VERSION)

    def session_ref(self, payload: Mapping[str, Any]) -> str | None:
        for key in ("session_id", "sessionId", "conversation_id"):
            if value := string(payload.get(key)):
                return value
        return None

    def request_text(self, hook_name: str, payload: Mapping[str, Any]) -> str | None:
        if hook_name != "UserPromptSubmit":
            return None
        return string(payload.get("prompt"))

    def normalise(self, hook_name: str, payload: Mapping[str, Any]) -> list[CapturedEvent]:
        raise NotImplementedError

    def render_delivery(self, hook_name: str, text: str) -> str | None:
        raise NotImplementedError

    def event(self, kind: EventKind, fields: Mapping[str, Any] | None = None) -> CapturedEvent:
        # The adapters qualified so far declare event_ids "none": no source id or offset.
        return CapturedEvent("", kind, None, None, clock.now(), dict(fields or {}))
