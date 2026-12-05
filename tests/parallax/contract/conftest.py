"""Store factories for the shared contract suite.

Every ``LedgerStore`` implementation registers a factory here and must pass all of
``test_store_contract.py``. P1 adds ``"sqlite"`` (S02/S03).
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from parallax.contracts.store import InMemoryLedgerStore, LedgerStore

StoreFactory = Callable[[Path], LedgerStore]

STORE_FACTORIES: dict[str, StoreFactory] = {
    "memory": lambda _tmp: InMemoryLedgerStore(),
}


@pytest.fixture(params=sorted(STORE_FACTORIES))
def store(request: pytest.FixtureRequest, tmp_path: Path) -> LedgerStore:
    factory = STORE_FACTORIES[request.param]
    return factory(tmp_path)
