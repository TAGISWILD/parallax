"""Background worker: ``python -m parallax.capture.background`` (spawned by hooks).

Runs outside any hook budget, processes the bounded observation queue once, and
exits. Failures are logged locally without payload text.
"""

from __future__ import annotations

import sys

from parallax.capture.checkpoints import run_observation_queue
from parallax.capture.log import log_failure
from parallax.capture.policy import load_policy, load_token_key
from parallax.store.paths import store_root
from parallax.store.sqlite import SqliteLedgerStore


def main() -> int:
    root = store_root()
    try:
        with SqliteLedgerStore(root, mode="cli") as store:
            run_observation_queue(store, store.root, load_policy(), load_token_key(store.root))
    except Exception as exc:  # never surface to the agent
        log_failure(root, "background", exc)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
