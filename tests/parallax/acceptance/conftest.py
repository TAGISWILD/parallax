from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from parallax.capture import identity
from parallax.capture.ingest import IngestResult, ingest_hook
from parallax.contracts.policy import CapturePolicy
from parallax.store.sqlite import SqliteLedgerStore
from tests.parallax.gitrepo import GitRepo

SESSION = "cc-session-1"


@dataclass
class Capture:
    repo: GitRepo
    task_id: str
    root: Path

    def payload(self, hook: str, session: str = SESSION, **extra: Any) -> dict[str, Any]:
        return {
            "session_id": session,
            "cwd": str(self.repo.path),
            "hook_event_name": hook,
            "permission_mode": "default",
            **extra,
        }

    def hook(
        self,
        hook: str,
        session: str = SESSION,
        *,
        policy: CapturePolicy | None = None,
        **extra: Any,
    ) -> IngestResult:
        return ingest_hook(
            hook,
            self.payload(hook, session, **extra),
            policy=policy or CapturePolicy(),
            background=False,
            scan_budget_ms=10_000,
        )

    def store(self) -> SqliteLedgerStore:
        return SqliteLedgerStore(self.root)


@pytest.fixture
def capture(
    git_repo: GitRepo, parallax_home: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Capture]:
    monkeypatch.setenv("PARALLAX_CLAUDE_CODE_VERSION", "2.1.247")
    with SqliteLedgerStore() as store:
        reg = identity.register(git_repo.path, store)
        task, _ = store.start_task(reg.repo.repo_id, "Fix the login redirect")
        identity.select_task(git_repo.path, store, task.task_id)
        root = store.root
    yield Capture(git_repo, task.task_id, root)


# P4 acceptance scenarios reuse the card fixture (additive; P3 owns this file).
from tests.parallax.unit.cards.conftest import cards  # noqa: E402, F401
