from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from parallax.contracts import clock
from parallax.contracts.store import InMemoryLedgerStore, LedgerStore
from parallax.store.sqlite import SqliteLedgerStore


@pytest.fixture(params=["memory", "sqlite"])
def ledger_factory(
    request: pytest.FixtureRequest, tmp_path: Path
) -> Iterator[Callable[[], LedgerStore]]:
    opened: list[SqliteLedgerStore] = []

    def create() -> LedgerStore:
        if request.param == "memory":
            return InMemoryLedgerStore()
        # Initialization metadata is outside the captured-event timeline, keeping
        # renderer goldens identical across stores without changing their clocks.
        with clock.use_clock(clock.FakeClock()):
            store = SqliteLedgerStore(tmp_path / f"ledger-{len(opened)}", fs_type=lambda _: "local")
        opened.append(store)
        return store

    yield create
    for store in opened:
        store.close()
