"""Provider approvals come from private user configuration, never repository TOML."""

from __future__ import annotations

import os
import stat
import sys
from pathlib import Path
from typing import Any

if sys.version_info >= (3, 11):
    import tomllib
else:
    import tomli as tomllib

from parallax.handoff.delivery import Approval, Destination, Field


def load_approval(root: Path, destination: Destination) -> Approval:
    path = root / "delivery.toml"
    try:
        info = path.lstat()
    except FileNotFoundError:
        return Approval(destination)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise ValueError("delivery.toml must be a regular, single-link file")
    if sys.platform != "win32" and (info.st_uid != os.getuid() or info.st_mode & 0o077):
        raise PermissionError("delivery.toml must be owner-only (chmod 600)")
    if info.st_size > 65_536:
        raise ValueError("delivery.toml exceeds 64 KiB")
    with path.open("rb") as stream:
        data: dict[str, Any] = tomllib.load(stream)
    rows = data.get("approvals", [])
    if not isinstance(rows, list):
        raise ValueError("delivery.toml approvals must be an array of tables")
    fields: set[Field] = set()
    for row in rows:
        if not isinstance(row, dict) or set(row) != {
            "adapter",
            "provider",
            "point",
            "adapter_version",
            "fields",
        }:
            raise ValueError("invalid delivery approval table")
        if not isinstance(row["fields"], list) or not all(
            isinstance(f, str) for f in row["fields"]
        ):
            raise ValueError("approval fields must be a list of field names")
        approved = frozenset(Field(f) for f in row["fields"])
        if all(
            row[key] == getattr(destination, key)
            for key in ("adapter", "provider", "point", "adapter_version")
        ):
            fields.update(approved)
    return Approval(destination, frozenset(fields))
