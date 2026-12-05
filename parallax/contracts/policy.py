"""Capture policy (01-contracts §3.3; v5 §5). Final values are decision D3."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import TypeVar

DEFAULT_ALLOWED_FIELDS: frozenset[str] = frozenset(
    {
        "tool",
        "target_path",
        "program",
        "command_digest",
        "exit_code",
        "outcome",
        "plan_items",
        "test_scope",
        "adapter_session_ref",
        "rate_limited",
    }
)

DEFAULT_EXCLUDE_GLOBS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "**/*.pem",
    "**/*.key",
    "**/id_*",
    "**/secrets/**",
)

DEFAULT_MAX_ENTRY_BYTES = 1 << 20  # 1 MiB
DEFAULT_SCAN_BUDGET_MS = 200

V = TypeVar("V")


@dataclass(frozen=True, slots=True)
class CapturePolicy:
    allowed_fields: frozenset[str] = DEFAULT_ALLOWED_FIELDS
    exclude_globs: tuple[str, ...] = DEFAULT_EXCLUDE_GLOBS  # before persistence and egress
    hide_excluded_paths: bool = True  # excluded entries become path_token only
    store_request_text: bool = False
    max_entry_bytes: int = DEFAULT_MAX_ENTRY_BYTES
    scan_budget_ms: int = DEFAULT_SCAN_BUDGET_MS

    def __post_init__(self) -> None:
        if self.max_entry_bytes <= 0:
            raise ValueError("max_entry_bytes must be positive")
        if self.scan_budget_ms <= 0:
            raise ValueError("scan_budget_ms must be positive")

    def allow_fields(self, fields: Mapping[str, V]) -> dict[str, V]:
        """Drop every field not on the allowlist. Never add or rename fields."""
        return {k: v for k, v in fields.items() if k in self.allowed_fields}


DEFAULT_POLICY = CapturePolicy()
