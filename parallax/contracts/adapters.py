"""Adapter protocol and capability manifests (01-contracts §3.2).

A manifest describes exactly one pinned adapter version and is written by P3 from
recorded fixtures. ``Adapter.manifest`` returns ``None`` for an unqualified version,
which limits that adapter to the MCP/CLI fallback.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol, runtime_checkable

from parallax.contracts.records import CapturedEvent, EventKind

Tri = Literal["yes", "no", "unknown"]


@dataclass(frozen=True, slots=True)
class CapabilityManifest:
    adapter: str
    version: str
    events: Mapping[EventKind, Tri]
    session_identity: Literal["stable", "unstable", "unknown"]
    event_ids: Literal["ids", "offsets", "none", "unknown"]
    ordering: Literal["ordered", "unordered", "unknown"]
    known_omissions: tuple[str, ...]  # e.g. "edits made outside tool calls"
    delivery: Mapping[str, Tri]  # "session_start", "prompt", "post_tool"
    payload_limit: str | None  # as documented, e.g. "10000 chars"
    shutdown: str  # what happens on kill / rate limit
    fixtures: tuple[str, ...]  # paths under tests/parallax/fixtures/adapters/

    def supports(self, kind: EventKind) -> Tri:
        """Whether the adapter emits ``kind``. Absent from the manifest means unknown."""
        return self.events.get(kind, "unknown")

    @property
    def can_be_contiguous(self) -> bool:
        """Only ids or durable offsets can ever support CONTIGUOUS coverage."""
        return self.event_ids in ("ids", "offsets")


@runtime_checkable
class Adapter(Protocol):
    name: str

    def manifest(self, version: str) -> CapabilityManifest | None:
        """``None`` means the version is unqualified."""
        ...

    def detect_version(self, payload: Mapping[str, Any]) -> str:
        """Pinned version string, or ``"unknown"``."""
        ...

    def normalise(self, hook_name: str, payload: Mapping[str, Any]) -> list[CapturedEvent]:
        """Allowlisted events for one hook payload. Unknown hooks yield ``[]``."""
        ...

    def render_delivery(self, hook_name: str, text: str) -> str | None:
        """Hook output that injects ``text``; ``None`` means unsupported (CLI fallback)."""
        ...
