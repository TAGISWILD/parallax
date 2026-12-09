"""Diagnostics safe to share: no paths, task text, IDs or raw exceptions."""

from __future__ import annotations

import shutil
from typing import Any

from parallax.contracts import CONTRACT_VERSION
from parallax.store.limits import DB_SOFT_CAP_BYTES
from parallax.store.sqlite import SqliteLedgerStore

MIN_FREE_BYTES = 16 * 1024 * 1024


def report(store: SqliteLedgerStore) -> dict[str, Any]:
    size = store.path.stat().st_size
    wal = store.path.with_name(store.path.name + "-wal")
    wal_bytes = wal.stat().st_size if wal.exists() else 0
    free = shutil.disk_usage(store.root).free
    with store.read_connection() as conn:
        counts = {
            table: int(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])
            for table in ("task", "session", "checkpoint", "capture_gap")
        }
        coverage = dict(
            conn.execute("SELECT coverage, COUNT(*) FROM session_capture_state GROUP BY coverage")
        )
        integrity = conn.execute("PRAGMA quick_check").fetchone()[0] == "ok"
    return {
        "schema_version": 1,
        "store_available": True,
        "integrity_ok": integrity,
        "contract_version": store.contract_version,
        "writer_compatible": store.contract_version == CONTRACT_VERSION,
        "database_bytes": size,
        "wal_bytes": wal_bytes,
        "free_bytes": free,
        "optional_ingestion_allowed": size + wal_bytes < DB_SOFT_CAP_BYTES
        and free >= MIN_FREE_BYTES,
        "hook_latency_ms": None,  # P1 does not persist a latency histogram.
        "counts": counts,
        "coverage": coverage,
    }


def not_initialised() -> dict[str, Any]:
    """No store exists yet: a fresh install, not damage. Nothing to recover."""
    return {
        "schema_version": 1,
        "store_available": False,
        "store_exists": False,
        "status": "no_store_yet",
        "next_step": "Run `parallax setup` to create the store and connect your coding apps.",
    }


def unavailable() -> dict[str, Any]:
    return {
        "schema_version": 1,
        "store_available": False,
        "store_exists": True,
        "recovery": "Keep the damaged store unchanged. Use a verified online backup or an explicit task archive to resume manually in a new store. Lost history cannot be reconstructed.",
    }
