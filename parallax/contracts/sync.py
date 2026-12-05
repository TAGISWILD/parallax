"""Team sync records (01-contracts §4.3). Shapes frozen in P0; P6 extends."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

PROTOCOL_VERSION = 1


@dataclass(frozen=True, slots=True)
class SyncOperation:
    operation_id: str
    actor: str  # filled from the authenticated identity server-side
    scope: str
    object_type: str
    object_id: str
    action: str
    expected_version: int | None
    request_digest: str  # canonical digest of the request body
    protocol_version: int
    depends_on: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Receipt:
    operation_id: str
    request_digest: str
    result: Literal["applied", "conflict", "rejected", "expired"]
    object_version: int | None  # no private response body


@dataclass(frozen=True, slots=True)
class SyncState:
    cursor: str  # opaque
    snapshot_watermark: str | None
    access_generation: str  # opaque
    rebuild: Literal["none", "required", "running"]
