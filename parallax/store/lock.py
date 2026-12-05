"""Inter-process file locks for migrations and task selection.

Uses OS byte-range/advisory locks (``fcntl.flock`` on POSIX, ``msvcrt.locking`` on
Windows), so a crashed holder releases the lock automatically and no stale-lock
heuristics are needed. Each ``FileLock`` opens its own descriptor, so two locks in
one process also exclude each other.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path
from types import TracebackType

from parallax.store.errors import MigrationLockedError

_POLL_S = 0.01


def _try_lock(fd: int) -> bool:
    if sys.platform == "win32":
        import msvcrt

        try:
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        except OSError:
            return False
        return True
    import fcntl

    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    if sys.platform == "win32":
        import msvcrt

        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(fd, fcntl.LOCK_UN)


class FileLock:
    def __init__(
        self, path: Path, timeout_ms: int, *, purpose: str = "migrating the store"
    ) -> None:
        self.path = path
        self.timeout_ms = timeout_ms
        self.purpose = purpose
        self._fd: int | None = None

    @property
    def held(self) -> bool:
        return self._fd is not None

    def acquire(self) -> None:
        if self._fd is not None:
            raise RuntimeError("lock already held by this FileLock")
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        deadline = time.monotonic() + self.timeout_ms / 1000
        while not _try_lock(fd):
            if time.monotonic() >= deadline:
                os.close(fd)
                raise MigrationLockedError(
                    f"another Parallax process is {self.purpose} ({self.path}); "
                    f"gave up after {self.timeout_ms} ms. Try again shortly."
                )
            time.sleep(_POLL_S)
        self._fd = fd

    def release(self) -> None:
        fd, self._fd = self._fd, None
        if fd is None:
            return
        try:
            _unlock(fd)
        finally:
            os.close(fd)

    def __enter__(self) -> FileLock:
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.release()
