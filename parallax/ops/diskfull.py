"""A guard for optional maintenance; explicit mutations always report failure."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from typing import TypeVar

from parallax.ops.doctor import MIN_FREE_BYTES
from parallax.store.errors import StoreFullError
from parallax.store.limits import DB_SOFT_CAP_BYTES
from parallax.store.sqlite import SqliteLedgerStore

T = TypeVar("T")


def optional(store: SqliteLedgerStore, operation: Callable[[], T]) -> T | None:
    wal = store.path.with_name(store.path.name + "-wal")
    size = store.path.stat().st_size + (wal.stat().st_size if wal.exists() else 0)
    if shutil.disk_usage(store.root).free < MIN_FREE_BYTES or size >= DB_SOFT_CAP_BYTES:
        return None
    try:
        return operation()
    except StoreFullError:
        return None
