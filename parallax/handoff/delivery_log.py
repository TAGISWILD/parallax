"""Payload-free local preparation receipts, outside the ledger schema.

S05 supplies a path under the configured application-data directory. Prepared
output is not proof that a hook ran or a provider received it. Retention is S08.
"""

from __future__ import annotations

import json
import os
import stat
import sys
from contextlib import suppress
from dataclasses import asdict
from pathlib import Path

from parallax.handoff.delivery import DeliveryRecord


def _require_no_traversal(directory: Path) -> None:
    if ".." in directory.parts:
        raise ValueError("delivery log directory cannot contain parent traversal")


def _write_all(fd: int, raw: bytes) -> None:
    if os.write(fd, raw) != len(raw):
        raise OSError("incomplete delivery receipt write")
    os.fsync(fd)


if sys.platform == "win32":
    # Windows has no dir_fd or O_NOFOLLOW, and POSIX modes do not describe
    # access. As with the store root (parallax.store.paths), privacy comes from
    # the per-user profile ACL that new entries inherit. Symlinks and junctions
    # are refused at every component; a swap between these checks and the open
    # cannot be excluded without directory handles.

    def _is_link(info: os.stat_result) -> bool:
        return stat.S_ISLNK(info.st_mode) or bool(
            info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )

    def _append(path: Path, raw: bytes) -> None:
        directory = path.parent
        _require_no_traversal(directory)
        current = Path(directory.anchor) if directory.is_absolute() else Path(".")
        for part in directory.parts[1:] if directory.is_absolute() else directory.parts:
            current = current / part
            with suppress(FileExistsError):
                os.mkdir(current)
            info = os.lstat(current)
            if _is_link(info) or not stat.S_ISDIR(info.st_mode):
                raise PermissionError("delivery log directory must not be a link or junction")
        with suppress(FileNotFoundError):
            if _is_link(os.lstat(path)):
                raise PermissionError("delivery log file must not be a link")
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_BINARY | os.O_NOINHERIT
        fd = os.open(path, flags, 0o600)
        try:
            file = os.fstat(fd)
            if not stat.S_ISREG(file.st_mode) or file.st_nlink != 1 or _is_link(os.lstat(path)):
                raise PermissionError("delivery log requires a single-link regular file")
            _write_all(fd, raw)
        finally:
            os.close(fd)

else:

    def _open_directory(path: Path) -> int:
        """Create missing components privately and pin the checked directory by FD."""
        _require_no_traversal(path)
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

    def _append(path: Path, raw: bytes) -> None:
        directory = _open_directory(path.parent)
        try:
            fd = os.open(
                path.name,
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
                _write_all(fd, raw)
            finally:
                os.close(fd)
        finally:
            os.close(directory)


class LocalDeliveryLog:
    def __init__(self, path: Path) -> None:
        self.path = path

    def record(self, record: DeliveryRecord) -> None:
        raw = (json.dumps(asdict(record), sort_keys=True) + "\n").encode("utf-8")
        _append(self.path, raw)
