"""Canonical digests shared by every phase."""

from __future__ import annotations

import hashlib

WITHHELD = "withheld"


def sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return "sha256:" + hashlib.sha256(raw).hexdigest()


def text_digest(text: str | None) -> str:
    """Digest of request text. Text withheld by policy has no digest to show:
    the store records the literal ``"withheld"`` rather than a fake hash."""
    return WITHHELD if text is None else sha256_hex(text)
