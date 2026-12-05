"""Local capture log. Never contains payload text, prompts, paths or command output
(v5 §9): only the time, the stage and the exception type."""

from __future__ import annotations

import contextlib
from pathlib import Path

from parallax.contracts import clock

LOG_FILE = "capture.log"
MAX_LOG_BYTES = 256 * 1024


def log_failure(root: Path, stage: str, exc: BaseException) -> None:
    with contextlib.suppress(OSError):
        path = root / LOG_FILE
        if path.exists() and path.stat().st_size > MAX_LOG_BYTES:
            path.replace(root / (LOG_FILE + ".1"))
        with path.open("a", encoding="utf-8") as fh:
            fh.write(f"{clock.now()} {stage} {type(exc).__name__}\n")
