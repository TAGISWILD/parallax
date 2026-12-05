"""Payload-free local preparation receipts, outside the ledger schema.

S05 supplies a path under the configured application-data directory. Prepared
output is not proof that a hook ran or a provider received it. Retention is S08.
"""

from __future__ import annotations

import json
import os
import stat
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

from parallax.handoff.delivery import DeliveryRecord


def _open_directory(path: Path) -> int:
    """Create missing components privately and pin the checked directory by FD."""
    if ".." in path.parts:
        raise ValueError("delivery log directory cannot contain parent traversal")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts[1:] if path.is_absolute() else path.parts:
            with suppress(FileExistsError):
                os.mkdir(part, mode=0o700, dir_fd=fd)
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        directory = os.fstat(fd)
        if directory.st_uid != os.getuid() or directory.st_mode & 0o077:
            raise PermissionError("delivery log requires an owner-only directory")
        return fd
    except BaseException:
        os.close(fd)
        raise


class LocalDeliveryLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def record(self, record: DeliveryRecord) -> None:
        raw = (json.dumps(asdict(record), sort_keys=True) + "\n").encode("utf-8")
        directory = _open_directory(self.path.parent)
        try:
            fd = os.open(
                self.path.name,
                os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK,
                0o600,
                dir_fd=directory,
            )
            try:
                file = os.fstat(fd)
                if (
                    not stat.S_ISREG(file.st_mode)
                    or file.st_uid != os.getuid()
                    or file.st_mode & 0o077
                    or file.st_nlink != 1
                ):
                    raise PermissionError("delivery log requires an owner-only regular file")
                if os.write(fd, raw) != len(raw):
                    raise OSError("incomplete delivery receipt write")
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            os.close(directory)
