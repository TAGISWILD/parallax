"""Local operational limits (decision D6; proposal values until D6 is agreed)."""

from __future__ import annotations

from typing import Literal

Mode = Literal["hook", "cli"]

DB_FILENAME = "ledger.db"
MIGRATION_LOCK_FILENAME = "migrate.lock"

BUSY_TIMEOUT_MS: dict[Mode, int] = {"hook": 250, "cli": 5000}
MIGRATION_LOCK_TIMEOUT_MS: dict[Mode, int] = {"hook": 250, "cli": 5000}

DB_SOFT_CAP_BYTES = 512 * 1024 * 1024
WAL_CHECKPOINT_BYTES = 64 * 1024 * 1024
EVENT_RETENTION_DAYS = 30

# Capture (P1 S08 to S11)
HOOK_BUDGET_MS = 1000  # whole Parallax share of one hook run
HOOK_SCAN_BUDGET_MS = 200  # worktree observation inside a hook
BACKGROUND_SCAN_BUDGET_MS = 10_000
CHECKPOINT_MIN_INTERVAL_S = 30  # per session; failure and end events are exempt
INACTIVITY_STALL_S = 15 * 60  # no events for this long: the session may have stalled
OBSERVE_QUEUE_MAX = 64
