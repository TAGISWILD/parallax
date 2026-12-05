"""UUIDv7 identifiers (01-contracts §1 rule 1; RFC 9562).

IDs are generated locally and are time-ordered: within one process, each new ID
compares greater than the previous one as a string. Paths, branches, remotes and
HEAD are observations, never IDs.
"""

from __future__ import annotations

import os
import re
import threading
import time
import uuid

_UUID7 = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")

_lock = threading.Lock()
_last_ms = -1
_last_seq = 0  # 12-bit counter in rand_a, for monotonicity within one millisecond


def new_id() -> str:
    """Return a new lowercase UUIDv7 string."""
    global _last_ms, _last_seq
    with _lock:
        ms = time.time_ns() // 1_000_000
        if ms <= _last_ms:
            ms = _last_ms
            _last_seq += 1
            if _last_seq > 0xFFF:  # counter exhausted: borrow the next millisecond
                ms += 1
                _last_seq = int.from_bytes(os.urandom(2), "big") & 0x3FF
        else:
            _last_seq = int.from_bytes(os.urandom(2), "big") & 0x3FF  # leave headroom
        _last_ms = ms
        seq = _last_seq
    rand_b = int.from_bytes(os.urandom(8), "big") & ((1 << 62) - 1)
    value = (ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= seq << 64
    value |= 0b10 << 62
    value |= rand_b
    return str(uuid.UUID(int=value))


def is_id(text: str) -> bool:
    return bool(_UUID7.match(text))


def id_millis(text: str) -> int:
    """Unix milliseconds encoded in a UUIDv7."""
    if not is_id(text):
        raise ValueError(f"not a UUIDv7: {text!r}")
    return uuid.UUID(text).int >> 80
