"""Store errors specific to the SQLite store. All derive from the contract's ``StoreError``."""

from __future__ import annotations

from parallax.contracts.store import IncompatibleStoreError, StoreError


class UnsafeLocationError(StoreError):
    """The store path is on a network or cloud-sync folder, or not owned by this user."""


class MigrationLockedError(StoreError):
    """Another process held the migration lock for longer than the allowed wait."""


class CorruptStoreError(StoreError):
    """The database exists but its metadata cannot be trusted."""


class StoreFullError(StoreError):
    """The disk or the database size cap is full. Optional ingestion must stop (v5 §9)."""


class StoreBusyError(StoreError):
    """Another writer held the database longer than the busy timeout."""


__all__ = [
    "CorruptStoreError",
    "IncompatibleStoreError",
    "MigrationLockedError",
    "StoreBusyError",
    "StoreError",
    "StoreFullError",
    "UnsafeLocationError",
]
