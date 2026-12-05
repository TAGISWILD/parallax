"""Publish new private files without replacing an existing user file."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from pathlib import Path


@contextmanager
def new_file(destination: Path) -> Iterator[Path]:
    parent = destination.expanduser().absolute().parent
    missing = []
    current = parent
    while not current.exists():
        missing.append(current)
        current = current.parent
    for directory in reversed(missing):
        with suppress(FileExistsError):
            directory.mkdir(mode=0o700)
    parent = parent.resolve()
    target = parent / destination.name
    fd, name = tempfile.mkstemp(prefix=".parallax-", dir=parent)
    os.close(fd)
    temporary = Path(name)
    try:
        yield temporary
        # Windows _commit (os.fsync) requires a writable descriptor.
        # r+b preserves the already-completed backup/archive bytes.
        with temporary.open("r+b") as stream:
            os.fsync(stream.fileno())
        # Atomic no-replace publication on the same filesystem. Never rename over
        # a user file, including an existing symlink or an earlier backup.
        os.link(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def write_new(destination: Path, data: bytes) -> None:
    with new_file(destination) as temporary, temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
